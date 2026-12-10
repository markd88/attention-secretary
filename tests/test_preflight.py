"""If `claude` works in the user's Terminal, the secretary starts; if it doesn't, the user is told why in plain words."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from attention.agents.preflight import Preflight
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


def check(tmp_path, fake, user=None):
    return Preflight(user or StaticUser(), tmp_path, run=fake).check()


def failed(report):
    return next(item for item in report["checks"] if not item["ok"])


def test_all_good_only_asks_for_the_version(tmp_path):
    """Attention only checks what it can know itself: the command is there and recent enough. Sign-in and the model
    are Claude's own business, so nothing else is run (no auth status, no model call)."""
    fake = FakeClaude(status={"loggedIn": False})
    report = check(tmp_path, fake)
    assert report["ok"] and [c["id"] for c in report["checks"]] == ["installed", "version"]
    assert [argv[1:] for argv, _ in fake.seen] == [["--version"]]


def test_not_installed(tmp_path):
    report = check(tmp_path, FakeClaude(), StaticUser(cli=None))
    assert not report["ok"] and failed(report)["id"] == "installed" and "install.sh" in failed(report)["fix"]


def test_too_old(tmp_path):
    report = check(tmp_path, FakeClaude(version="1.0.90 (Claude Code)"))
    assert failed(report)["id"] == "version" and "claude update" in failed(report)["fix"]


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
    results = [{"ok": False, "checks": [], "summary": "未找到可调用的 Claude Code 命令", "fix": "安装"}, {"ok": True, "checks": []}]
    host.preflight = SimpleNamespace(check=lambda: results.pop(0))
    opened = []
    host.terminals.open = lambda key, title, request, *a, **k: opened.append(key)
    asyncio.run(host._setup_ready()) or host._ensure_secretary_terminal()
    assert host.setup["ok"] is False and opened == []          # not started; the user sees why
    assert asyncio.run(host.recheck_setup())["ok"] is True       # the user installed it and clicked "重新检查"
    assert asyncio.run(host._setup_ready())
    host._ensure_secretary_terminal()
    assert opened == [SECRETARY]
    host.store.close()


def test_detected_desktop_does_not_claim_cli_support(tmp_path):
    user=StaticUser(cli=None)
    user.discovery=lambda:{"desktop_present":True}
    report=check(tmp_path,FakeClaude(),user)
    assert "桌面 App" in report["summary"] and "未找到" in report["summary"]


def test_recheck_finds_working_desktop_claude_after_codex_only_setup(tmp_path, monkeypatch):
    monkeypatch.setattr("attention.agents.user_claude.SYSTEM_BIN_DIRS", ())

    def shell(*args, **kwargs):
        return SimpleNamespace(stdout=f"{ENV_MARK}\nHOME={tmp_path}\0PATH=/usr/bin\0\n{CLI_MARK}\n")

    user = UserClaude(run=shell, base_env={"HOME": str(tmp_path)})
    assert user.cli_path() is None
    cache = tmp_path / "Library/Application Support/Claude/claude-code"
    for version in ("2.1.9", "2.1.10", "2.1.11"):
        cli = cache / version / "build/claude.app/Contents/MacOS/claude"
        cli.parent.mkdir(parents=True)
        cli.write_text("#!/bin/sh\n" + ("exit 1" if version == "2.1.11" else f"echo '{version} (Claude Code)'"))
        cli.chmod(0o700)
    user.refresh()
    assert user.cli_path() == cache / "2.1.10/build/claude.app/Contents/MacOS/claude"
    terminal = tmp_path / ".local/bin/claude"
    terminal.parent.mkdir(parents=True)
    terminal.touch(mode=0o700)
    user.refresh()
    assert user.cli_path() == terminal
