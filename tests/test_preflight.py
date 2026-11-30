"""If `claude` works in the user's Terminal, the secretary starts; if it doesn't, the user is told why in plain words."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from attention.agents.preflight import Preflight, classify
from attention.agents.user_claude import ENV_MARK, CLI_MARK, UserClaude


class FakeClaude:
    """Answers the commands the checks run, like a Claude Code install in a given state."""
    def __init__(self, version="2.1.330 (Claude Code)", status=None, call=None):
        self.version, self.status = version, status if status is not None else {"loggedIn": True, "authMethod": "claude.ai"}
        self.call = call or {"returncode": 0, "stdout": json.dumps({"is_error": False, "result": "OK"}), "stderr": ""}
        self.seen = []

    def __call__(self, argv, **kwargs):
        self.seen.append((argv, kwargs))
        if argv[1:] == ["--version"]:
            return SimpleNamespace(returncode=0, stdout=self.version, stderr="")
        if argv[1:3] == ["auth", "status"]:
            return SimpleNamespace(returncode=0, stdout=json.dumps(self.status), stderr="")
        return SimpleNamespace(**self.call)


class StaticUser:
    def __init__(self, cli="/opt/claude"):
        self.cli, self.shell_error = cli, None

    def refresh(self):
        pass

    def cli_path(self):
        return Path(self.cli) if self.cli else None

    def launch_env(self):
        return {"PATH": "/usr/bin"}

    def connection_settings(self):
        return {"apiKeyHelper": "/bin/helper"}

    def model(self):
        return "chosen"


def check(tmp_path, fake, user=None, call_model=True):
    return Preflight(user or StaticUser(), tmp_path, run=fake).check(call_model=call_model)


def failed(report):
    return next(item for item in report["checks"] if not item["ok"])


@pytest.mark.parametrize("payload", [[], "bad", None, 1, {"result":"OK"}, {"is_error":0,"result":"OK"}, {"is_error":False,"result":""}])
def test_non_object_model_reply_is_unknown_failure_not_crash(tmp_path,payload):
    fake=FakeClaude(call={"returncode":0,"stdout":json.dumps(payload),"stderr":""})
    report=check(tmp_path,fake)
    assert not report['ok'] and failed(report)['failure_category']=='unknown'


def test_model_timeout_has_structured_category_without_error_text_classification(tmp_path):
    fake=FakeClaude()
    def run(argv,**kwargs):
        if '-p' in argv:raise subprocess.TimeoutExpired(argv,120)
        return fake(argv,**kwargs)
    report=check(tmp_path,run)
    assert failed(report)['failure_category']=='start_timeout'


def test_all_good(tmp_path):
    fake = FakeClaude()
    report = check(tmp_path, fake)
    assert report["ok"] and [c["id"] for c in report["checks"]] == ["installed", "version", "login", "model"]
    call = fake.seen[-1][0]   # the model check launches like the secretary: settings skipped, connection carried
    assert call[call.index("--setting-sources") + 1] == "" and call[call.index("--model") + 1] == "chosen"


@pytest.mark.parametrize("status", [{}, [], "bad", {"loggedIn": "true"}])
def test_malformed_login_is_unknown_without_model_call(tmp_path, status):
    fake = FakeClaude(status=status)
    report = check(tmp_path, fake, call_model=False)
    assert report["ok"] is False
    assert next(c for c in report["checks"] if c["id"] == "login")["level"] == "unknown"
    assert not any("-p" in args for args, _ in fake.seen)


def test_unknown_login_can_be_verified_by_explicit_call(tmp_path):
    fake = FakeClaude(status={})
    report = check(tmp_path, fake, call_model=True)
    assert report["ok"] is True
    assert next(c for c in report["checks"] if c["id"] == "login")["level"] == "unknown"
    assert next(c for c in report["checks"] if c["id"] == "model")["ok"] is True


def test_naive_expiry_is_unknown_not_a_crash(tmp_path):
    report = check(tmp_path, FakeClaude(status={"loggedIn":True,"loginExpiresAt":"2026-11-30T10:00:00"}),call_model=False)
    assert next(c for c in report["checks"] if c["id"] == "expiry")["level"] == "unknown"


def test_not_installed(tmp_path):
    report = check(tmp_path, FakeClaude(), StaticUser(cli=None))
    assert not report["ok"] and failed(report)["id"] == "installed" and "install.sh" in failed(report)["fix"]


def test_too_old(tmp_path):
    report = check(tmp_path, FakeClaude(version="1.0.90 (Claude Code)"))
    assert failed(report)["id"] == "version" and "claude update" in failed(report)["fix"]


def test_not_signed_in_does_not_stop_the_secretary(tmp_path):
    """Claude shows its own sign-in screen in the secretary's tab; the user signs in there."""
    fake = FakeClaude(status={"loggedIn": False})
    report = check(tmp_path, fake)
    login = next(c for c in report["checks"] if c["id"] == "login")
    assert report["ok"] and login["level"] == "sign_in" and "终端里按提示登录" in login["detail"]
    assert not any(argv[1:2] == ["-p"] for argv, _ in fake.seen)        # no model call that can only fail


def test_a_model_call_refused_for_login_is_signing_in_later(tmp_path):
    text = "API Error: 401 Invalid API key · Please run /login"
    report = check(tmp_path, FakeClaude(call={"returncode": 1, "stdout": json.dumps({"is_error": True, "result": text}), "stderr": ""}))
    assert report["ok"] and report["checks"][-1]["level"] == "sign_in"


def test_sign_in_about_to_expire_is_a_warning(tmp_path):
    soon = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    report = check(tmp_path, FakeClaude(status={"loggedIn": True, "loginExpiresAt": soon}), call_model=False)
    expiry = next(item for item in report["checks"] if item["id"] == "expiry")
    assert report["ok"] and expiry["level"] == "warning" and "天后过期" in expiry["detail"]


@pytest.mark.parametrize("text,reason", [
    ("Error: getaddrinfo ENOTFOUND api.anthropic.com", "网络"),
    ("Claude AI usage limit reached", "额度"),
    ("Your organization policy does not allow this provider", "策略"),
])
def test_failed_model_call_is_explained(tmp_path, text, reason):
    fake = FakeClaude(call={"returncode": 1, "stdout": json.dumps({"is_error": True, "result": text}), "stderr": ""})
    report = check(tmp_path, fake)
    assert failed(report)["id"] == "model" and reason in failed(report)["detail"] and text[:20] in failed(report)["detail"]


def test_classify_falls_back_to_trying_in_the_terminal():
    assert "终端" in classify("something unexpected")[1]


def test_terminal_environment_and_claude_are_read_from_a_login_shell(tmp_path):
    binary = tmp_path / "bin/claude"
    binary.parent.mkdir()
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o700)
    def run(argv, **kwargs):
        assert argv[1:3] == ["-l", "-i"]  # same startup files as a new Terminal window
        body = f"motd noise\n{ENV_MARK}\n" + "\0".join([f"PATH={binary.parent}:/usr/bin", "HTTPS_PROXY=http://p:1", "SHLVL=2",
                                                    "CLAUDECODE=1", f"HOME={tmp_path}"]) + f"\n{CLI_MARK}\n{binary}\n"
        return SimpleNamespace(returncode=0, stdout=body.encode(), stderr=b"")
    user = UserClaude(shell="/bin/zsh", run=run, base_env={"HOME": str(tmp_path)})
    assert user.cli_path() == binary
    env = user.environment()
    assert env["HTTPS_PROXY"] == "http://p:1" and "SHLVL" not in env and "CLAUDECODE" not in env
    assert user.config_dir() == tmp_path / ".claude"


def test_known_cli_location_found_when_login_shell_path_is_missing(tmp_path):
    binary=tmp_path/".local/bin/claude";binary.parent.mkdir(parents=True);binary.write_text("#!/bin/sh\n");binary.chmod(0o700)
    def run(*args,**kwargs):
        return SimpleNamespace(returncode=1,stdout=f"{ENV_MARK}\nHOME={tmp_path}\0PATH=/usr/bin\0\n{CLI_MARK}\n",stderr="")
    user=UserClaude(run=run,base_env={"HOME":str(tmp_path)})
    assert user.cli_path()==binary
    assert user.discovery()["source"]=="known_location"


def test_detected_desktop_does_not_claim_cli_support(tmp_path):
    user=StaticUser(cli=None)
    user.discovery=lambda:{"desktop_present":True}
    report=check(tmp_path,FakeClaude(),user)
    assert "桌面 App" in report["summary"] and "未找到" in report["summary"]


def test_a_broken_shell_falls_back_to_common_install_places(tmp_path):
    def run(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, 20)
    user = UserClaude(shell="/bin/zsh", run=run, base_env={"HOME": str(tmp_path), "PATH": "/usr/bin"})
    path = user.environment()["PATH"]
    assert user.shell_error and ".local/bin" in path


def test_secretary_waits_for_a_passing_check_and_starts_after_recheck(case):
    from attention.contracts import ConnectionProfile, RuntimeSettings
    from attention.daemon import build_host
    from attention.agents.terminals import SECRETARY
    host = build_host(case.paths, RuntimeSettings(), ConnectionProfile(profile_id="p", cli_path=Path("/usr/bin/true")))
    results = [{"ok": False, "checks": [], "summary": "已登录：Claude Code 还没登录。", "fix": "在终端运行 `claude`"},
               {"ok": True, "checks": []}]
    host.preflight = SimpleNamespace(check=lambda call_model: results[0] if not call_model else results[1])
    opened = []
    host.terminals.open = lambda key, title, request, *a, **k: opened.append(key)
    asyncio.run(host._setup_ready()) or host._ensure_secretary_terminal()
    assert host.setup["ok"] is False and opened == []          # not started; the user sees why
    assert asyncio.run(host.recheck_setup())["ok"] is True       # the user clicked "重新检查"
    assert asyncio.run(host._setup_ready())
    host._ensure_secretary_terminal()
    assert opened == [SECRETARY]
    host.store.close()
