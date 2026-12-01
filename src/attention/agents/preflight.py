"""Before the secretary starts: can Attention start the user's Claude Code or Codex? Only what Attention itself can
know: the command is there and recent enough. Sign-in, model and quota are the tool's own business: it shows them in
the secretary's terminal, and a turn that fails on one of them is noticed afterwards (failure_kind).
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
import subprocess

from attention.i18n import tr

MIN_VERSION = (2, 1, 0)
INSTALL_HINT = "curl -fsSL https://claude.ai/install.sh | bash"


def _check(ident, label, ok, detail="", fix="", level=None, failure_category=None):
    result={"id": ident, "label": label, "ok": ok, "level": level or ("ok" if ok else "error"), "detail": detail, "fix": fix}
    if failure_category is not None and ok is False:result["failure_category"]=failure_category
    return result


def _version(text: str):
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    return tuple(int(part) for part in match.groups()) if match else None


def failure_kind(text: str) -> str:
    """"temporary" (network, gateway, overload: retry quietly) or "lasting" (login, quota, policy, model: tell the user)."""
    low = (text or "").lower()
    lasting = ("invalid api key", "401", "403", "unauthorized", "authentication", "not logged in", "/login", "expired",
               "usage limit", "quota", "credit balance", "billing", "subscription", "payment", "policy", "not allowed",
               "invalid model", "model not found", "does not exist")
    if any(word in low for word in lasting):
        return "lasting"
    return "temporary"


class Preflight:
    def __init__(self, user_claude, workspace: Path, run=subprocess.run, clock=None):
        self.user, self.workspace, self.run = user_claude, Path(workspace), run
        self.clock = clock

    def _now(self):
        return self.clock.now() if self.clock else datetime.now(timezone.utc)

    def check(self) -> dict:
        self.user.refresh()
        checks = []
        cli = self.user.cli_path()
        discovery = self.user.discovery() if hasattr(self.user, "discovery") else {}
        if cli is None:
            detail = tr("未找到可调用的 Claude Code 命令，不一定代表没有安装桌面 App。")
            if discovery.get("desktop_present"):
                detail = tr("检测到 Claude 桌面 App，但未找到 Attention 可调用的 claude 命令。")
            checks.append(_check("installed", tr("可调用 Claude Code"), False,
                                 detail + (tr("（{error}）", error=tr(self.user.shell_error)) if self.user.shell_error else ""),
                                 tr("先在新终端运行 claude --version；若找不到，再安装命令行版：`{hint}`。装好后点重新检查。", hint=INSTALL_HINT)))
            return self._report(checks)
        checks.append(_check("installed", tr("可调用 Claude Code"), True, str(cli)))
        env = self.user.launch_env()
        try:
            out = self.run([str(cli), "--version"], capture_output=True, text=True, timeout=30, env=env).stdout
        except (OSError, subprocess.SubprocessError):
            out = ""
        version = _version(out)
        if version is None:
            checks.append(_check("version", tr("版本够新"), False, tr("运行 `claude --version` 没有结果。"), tr("在终端运行 `claude --version` 看看报什么错。")))
            return self._report(checks)
        shown = ".".join(map(str, version))
        if version < MIN_VERSION:
            checks.append(_check("version", tr("版本够新"), False, tr("当前 {current}，需要 {needed} 或更新。", current=shown, needed=".".join(map(str, MIN_VERSION))),
                                 tr("在终端运行 `claude update`。"), failure_category="version_unsupported"))
            return self._report(checks)
        checks.append(_check("version", tr("版本够新"), True, shown))
        return self._report(checks)

    def _report(self, checks: list) -> dict:
        failed = next((check for check in checks if check["ok"] is False), None)
        return {"ok": failed is None, "checks": checks, "checked_at": self._now().isoformat(),
                "summary": None if failed is None else failed["detail"], "fix": None if failed is None else failed["fix"]}


CODEX_MIN_VERSION = (0, 169, 0)   # hooks, notify and developer_instructions as Attention uses them


class CodexPreflight:
    """The same startup checks for a secretary on Codex: installed and recent enough."""

    def __init__(self, user_claude, workspace: Path, run=subprocess.run, clock=None):
        self.user, self.workspace, self.run, self.clock = user_claude, Path(workspace), run, clock

    def _now(self):
        return self.clock.now() if self.clock is not None else datetime.now().astimezone()

    _report = Preflight._report

    def check(self) -> dict:
        from attention.agents import codex
        self.user.refresh()
        env = self.user.environment()
        cli = codex.find(env)
        if cli is None:
            return self._report([_check("installed", tr("可调用 Codex"), False, tr("在你的终端里找不到 codex 命令。"),
                                        tr("在终端安装 Codex：`npm install -g @openai/codex`，登录后点重新检查。"))])
        checks = [_check("installed", tr("可调用 Codex"), True, str(cli))]
        try:
            out = self.run([str(cli), "--version"], capture_output=True, text=True, timeout=30, env=env).stdout
        except (OSError, subprocess.SubprocessError):
            out = ""
        version = _version(out)
        if version is None or version < CODEX_MIN_VERSION:
            shown = ".".join(map(str, version)) if version else tr("未知")
            checks.append(_check("version", tr("版本够新"), False, tr("当前 {current}，需要 {needed} 或更新。", current=shown, needed=".".join(map(str, CODEX_MIN_VERSION))),
                                 tr("在终端运行 `codex update`。"), failure_category="version_unsupported"))
            return self._report(checks)
        checks.append(_check("version", tr("版本够新"), True, ".".join(map(str, version))))
        return self._report(checks)


class ToolPreflight:
    """Startup checks for whichever tool the secretary runs on (Settings › AI 工具)."""

    def __init__(self, claude, codex, tool_of):
        self.claude, self.codex, self.tool_of = claude, codex, tool_of

    def check(self) -> dict:
        return (self.codex if self.tool_of() == "codex" else self.claude).check()

    def check_tool(self, tool: str) -> dict:
        """Before switching to `tool`: it is there and recent enough."""
        return (self.codex if tool == "codex" else self.claude).check()
