"""Real loopback service with a synthetic ledger; no models or LaunchAgent installation."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time
from urllib.request import Request, urlopen

import pytest

from conftest import component

REPO = Path(__file__).resolve().parents[1]


def start_service(case):
    daemon = component("attention.daemon")
    env = {key: os.environ[key] for key in ("PATH", "LANG", "TMPDIR") if key in os.environ}
    env["PYTHONPATH"] = str(REPO / "src")
    process = subprocess.Popen([sys.executable, "-m", "attention.cli", "serve", "--root-dir", str(case.paths.root_dir)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    endpoint = case.paths.root_dir / "runtime" / "endpoint.json"
    deadline = time.monotonic() + 30   # generous: CI Macs can be slow
    while time.monotonic() < deadline:
        if endpoint.exists():
            data = daemon.read_endpoint(endpoint)
            try:
                service_request(data, "/v1/identity")
                return daemon, process, data
            except OSError:
                pass
        if process.poll() is not None:
            stdout, stderr = process.communicate()
            pytest.fail(f"Service exited: {stdout.decode()} {stderr.decode()}")
        time.sleep(.02)
    process.terminate()
    process.communicate(timeout=15)
    pytest.fail("Service did not publish an authenticated endpoint")


def service_request(data, path, body=None):
    request = Request(data["origin"] + path, method="GET" if body is None else "POST",
                      data=None if body is None else json.dumps(body).encode(),
                      headers={"Authorization": "Bearer " + data["ui_capability"], "Origin": data["origin"], "Content-Type": "application/json"})
    with urlopen(request, timeout=5) as response:
        return json.load(response)


def end_service(daemon, process, paths):
    try:
        daemon.stop(paths)
        process.communicate(timeout=60)   # the Intel CI Mac has taken over 30 s to stop (0.1.7 release build)
    finally:
        if process.poll() is None:
            process.terminate()
            process.communicate(timeout=15)


def test_ui_exit_does_not_stop_host(case):
    daemon, process, data = start_service(case)
    try:
        # A separate client exits; it never owns or terminates the service.
        client = subprocess.run([sys.executable, "-c", "pass"], timeout=5)
        assert client.returncode == 0
        assert process.poll() is None
        assert service_request(data, "/v1/status")["service"]["state"] == "idle"
    finally:
        end_service(daemon, process, case.paths)


def test_offline_service_says_so_and_accepted_input_survives_restart(case):
    from attention.contracts import ActorContext
    from attention.daemon import SystemClock
    from attention.runtime.inbox import Inbox
    from attention.runtime.store import RuntimeStore
    daemon, process, data = start_service(case)
    # Claude Code is found the way the Terminal finds it, but model work was not enabled for this service.
    offline = service_request(data, "/v1/status")["service"]["availability"]
    assert offline["online"] is False and offline["reason"] in {"disabled", "unconfigured"}
    end_service(daemon, process, case.paths)
    store = RuntimeStore(case.paths.database_path(), SystemClock())
    store.migrate()
    Inbox(store).receive_user_message("Retain this input", ActorContext(kind="user", actor_id="ui"), None, "durable-1")
    store.close()
    daemon, process, again = start_service(case)
    try:
        assert again["boot_id"] != data["boot_id"]
        status = service_request(again, "/v1/status")
        assert status["service"]["state"] == "idle"
        assert status["messages"][0]["text"] == "Retain this input"
        assert status["runs"] == []
    finally:
        end_service(daemon, process, case.paths)


def test_process_identity_does_not_require_setuid_ps(monkeypatch):
    from attention.runtime.supervisor import process_identity
    def denied(*args, **kwargs):
        raise PermissionError("setuid executable cannot run inside seatbelt")
    monkeypatch.setattr(subprocess, "run", denied)
    assert process_identity(os.getpid()) is not None


def test_stop_cannot_kill_unowned_process(case):
    daemon = component("attention.daemon")
    from attention.runtime.supervisor import process_identity
    process = subprocess.Popen([sys.executable, "-c", "import signal; signal.pause()"])
    path = case.paths.root_dir / "runtime" / "endpoint.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"origin":"http://127.0.0.1:9", "boot_id":"not-our-service", "ui_capability":"x" * 40,
                                "pid":process.pid, "process_identity":process_identity(process.pid)}))
    path.chmod(0o600)
    try:
        with pytest.raises((ValueError, OSError)):
            daemon.stop(case.paths)
        assert process.poll() is None
    finally:
        process.terminate()
        process.wait(timeout=15)


@pytest.mark.parametrize("origin", ["https://remote.example", "http://localhost:90", "http://127.0.0.1:90/path", "http://token@127.0.0.1:90", "http://127.0.0.1:90#fragment"])
def test_invalid_endpoint_not_loaded(tmp_path, origin):
    daemon = component("attention.daemon")
    path = tmp_path / "endpoint.json"
    path.write_text(json.dumps({"origin":origin,"boot_id":"fixture","ui_capability":"x"*40,"pid":os.getpid(),"process_identity":"fixture"}))
    path.chmod(0o600)
    with pytest.raises(ValueError):
        daemon.read_endpoint(path)


def test_failed_first_install_removes_only_its_new_descriptor(tmp_path,monkeypatch):
    from attention import daemon
    from attention.config import RuntimePaths
    from types import SimpleNamespace
    monkeypatch.setattr(Path,"home",classmethod(lambda cls:tmp_path))
    def run(args,**kwargs):
        if args[1]=="bootstrap":
            raise subprocess.CalledProcessError(1,args)
        return SimpleNamespace(returncode=1)
    monkeypatch.setattr(daemon.subprocess,"run",run)
    paths=RuntimePaths(root_dir=tmp_path/"data")
    with pytest.raises(subprocess.CalledProcessError):
        daemon.install(Path("/private/tmp/attention-backend"),paths,confirmed=True)
    assert not (tmp_path/"Library/LaunchAgents/ai.attention.host.plist").exists()


def test_launchagent_model_connection_is_explicit_and_not_in_environment(case):
    daemon = component("attention.daemon")
    profile = case.root / "private-connection.json"
    profile.write_text('{"env":{"ANTHROPIC_AUTH_TOKEN":"fixture-secret"}}')
    profile.chmod(0o600)
    plan = daemon.launchd_plist(Path('/private/tmp/attention-backend'),case.paths,profile_file=profile,enable_model=True)
    assert "--enable-model" in plan["ProgramArguments"]
    assert plan["ProgramArguments"][plan["ProgramArguments"].index("--profile-file") + 1] == str(profile.resolve())
    assert "fixture-secret" not in json.dumps(plan)
    default = daemon.launchd_plist(Path('/private/tmp/attention-backend'),case.paths)
    assert "--enable-model" not in default["ProgramArguments"]


def test_endpoint_must_be_private_and_not_symlinked(tmp_path):
    daemon = component("attention.daemon")
    path = tmp_path / "endpoint.json"
    path.write_text(json.dumps({"origin":"http://127.0.0.1:90","boot_id":"fixture","ui_capability":"x"*40,"pid":os.getpid(),"process_identity":"fixture"}))
    path.chmod(0o644)
    with pytest.raises(ValueError):
        daemon.read_endpoint(path)
    path.chmod(0o600)
    link = tmp_path / "link.json"
    link.symlink_to(path)
    with pytest.raises(ValueError):
        daemon.read_endpoint(link)


def test_release_package_not_source_checkout_dependency(case, tmp_path):
    import shutil
    bundle = Path(os.environ.get("ATTENTION_APP_BUNDLE", str(REPO / "dist/Attention.app")))
    if not bundle.exists():
        if os.environ.get("ATTENTION_REQUIRE_PACKAGE") == "1":
            pytest.fail("Required .app package has not been built")
        pytest.skip("Run build_app.py for the package acceptance gate")
    copy = tmp_path / "clean/Attention.app"
    copy.parent.mkdir()
    shutil.copytree(bundle, copy, symlinks=True)
    profile = tmp_path / "deny-source.sb"
    profile.write_text('(version 1) (allow default) (deny file-read* (subpath ' + json.dumps(str(REPO)) + '))')
    env = {"PATH":"/usr/bin:/bin", "HOME":str(tmp_path), "LANG":"en_US.UTF-8"}
    binary = copy / "Contents/Resources/backend/attention-backend"
    process = subprocess.Popen(["/usr/bin/sandbox-exec", "-f", str(profile), str(binary), "serve", "--root-dir", str(case.paths.root_dir)], cwd=copy.parent, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    daemon = component("attention.daemon")
    try:
        deadline = time.monotonic() + 15
        endpoint = case.paths.root_dir / "runtime/endpoint.json"
        while not endpoint.exists() and time.monotonic() < deadline and process.poll() is None:
            time.sleep(.02)
        if not endpoint.exists():
            process.terminate() if process.poll() is None else None
            out, err = process.communicate(timeout=5)
            pytest.fail(f"Relocated package failed without checkout access: {out.decode()} {err.decode()}")
        data = daemon.read_endpoint(endpoint)
        status = service_request(data, "/v1/status")
        assert status["service"]["state"] in {"idle", "running"} and "tasks" not in status
        # Force a menu rebuild when the shell follows the Host's language.
        initial_language = "en" if status["service"]["language"] == "zh" else "zh"
        snapshot = tmp_path / "native-window.png"
        ui = subprocess.run([str(copy / "Contents/MacOS/Attention"), "--runtime-root", str(case.paths.root_dir),
                             "-uiLanguage", initial_language,
                             "--snapshot", str(snapshot), "--quit-after-snapshot"], cwd=copy.parent, env=env, capture_output=True, timeout=30)
        assert ui.returncode == 0, ui.stderr.decode()
        assert snapshot.exists() and snapshot.stat().st_size > 1000
        print("NATIVE_SCREENSHOT:", snapshot)
        assert process.poll() is None
        assert service_request(data, "/v1/status")["runs"] == []
        context = tmp_path / "mcp-context.json"
        context.write_text(json.dumps({"origin":data["origin"], "capability":"test-only", "tools":[]}))
        payload = json.dumps({"jsonrpc":"2.0","id":1,"method":"ping"}) + "\n"
        mcp = subprocess.run([str(binary), "mcp-stdio", "--context", str(context)], input=payload, env=env, cwd=copy.parent, capture_output=True, text=True, timeout=5)
        assert mcp.returncode == 0, mcp.stderr
        assert json.loads(mcp.stdout)["result"] == {}
    finally:
        end_service(daemon, process, case.paths)
