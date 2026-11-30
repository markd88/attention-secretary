"""Before the secretary starts: can the user's Claude actually run? Each failed check says why, in plain Chinese.

1. installed  2. version  3. signed in  4. sign-in not about to expire  5. one tiny real model call, launched the
same way agents are. Checks 1-4 cost nothing; check 5 sends one short request and only runs when asked for.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import tempfile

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


def classify(text: str) -> tuple[str, str]:
    """Turn Claude's own error text into a reason and a fix the user can act on."""
    low = (text or "").lower()
    if any(word in low for word in ("enotfound", "econnrefused", "econnreset", "etimedout", "network", "fetch failed",
                                    "getaddrinfo", "socket hang up", "unable to connect", "connection error")):
        return tr("连不上模型服务，可能是网络断了或代理不通。"), tr("检查网络或代理，然后点\"重新检查\"。")
    if any(word in low for word in ("rate limit", "429", "usage limit", "quota", "credit balance", "overloaded", "limit reached")):
        return tr("额度用完了，或者请求太多被限流。"), tr("等额度恢复，或在终端运行 `claude` 看具体限制。")
    if any(word in low for word in ("invalid api key", "401", "unauthorized", "authentication", "expired", "not logged in",
                                    "please run /login", "oauth", "invalid x-api-key", "apikeyhelper")):
        return tr("登录失效或令牌无效。"), tr("在终端运行 `claude`，按提示用 `/login` 重新登录。")
    if any(word in low for word in ("organization", "policy", "not allowed", "forcelogin", "managed settings", "disabled by")):
        return tr("被组织或公司的策略拦住了。"), tr("联系管理员，或换一个允许使用的账号。")
    if "model" in low and any(word in low for word in ("not found", "not available", "does not exist", "invalid model")):
        return tr("设置里选的模型用不了。"), tr("在终端运行 `claude`，用 `/model` 换一个可用的模型。")
    return tr("模型调用失败。"), tr("在终端运行 `claude` 试一下；能正常对话后再点\"重新检查\"。")



def failure_kind(text: str) -> str:
    """"temporary" (network, gateway, overload: retry quietly) or "lasting" (login, quota, policy, model: tell the user)."""
    low = (text or "").lower()
    lasting = ("invalid api key", "401", "403", "unauthorized", "authentication", "not logged in", "/login", "expired",
               "usage limit", "quota", "credit balance", "billing", "subscription", "payment", "policy", "not allowed",
               "invalid model", "model not found", "does not exist")
    if any(word in low for word in lasting):
        return "lasting"
    return "temporary"


def classify_for(text: str, tool: str) -> tuple[str, str]:
    """classify(), with the fix pointing at the tool the user actually uses."""
    reason, fix = classify(text)
    if tool == "codex":
        fix = (fix.replace("用 `/login` 重新登录", "用 `codex login` 重新登录").replace("`/login`", "`codex login`")
                  .replace("`claude`", "`codex`").replace("`/model`", "`/model`"))
    return reason, fix


class Preflight:
    def __init__(self, user_claude, workspace: Path, run=subprocess.run, clock=None):
        self.user, self.workspace, self.run = user_claude, Path(workspace), run
        self.clock = clock

    def _now(self):
        return self.clock.now() if self.clock else datetime.now(timezone.utc)

    def check(self, call_model: bool = False) -> dict:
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
                                 tr("先在新终端运行 claude --version；若找不到，再安装命令行版：`{hint}`。登录后点重新检查。", hint=INSTALL_HINT)))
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
        status = None
        try:
            result = self.run([str(cli), "auth", "status", "--json"], capture_output=True, text=True, timeout=30, env=env)
            status = json.loads(result.stdout)
            if result.returncode != 0 or not isinstance(status, dict) or type(status.get("loggedIn")) is not bool:
                status = None
        except (OSError, subprocess.SubprocessError, ValueError):
            status = None
        if status is not None and status.get("loggedIn") is False:
            # Not a reason to stop: the secretary starts in its tab, where Claude shows its own sign-in screen.
            checks.append(_sign_in_later("Claude Code"))
            return self._report(checks)
        method = (status or {}).get("authMethod") or tr("未知方式")
        checks.append(_check("login", tr("已登录"), True if status else None,
                             tr("登录方式：{method}", method=method) if status else tr("无法读取登录状态，靠下一项实际调用来确认"),
                             "" if status else tr("在终端运行 `claude`，按提示登录；登录好后点\"重新检查\"。"),
                             level=None if status else "unknown"))
        expires = (status or {}).get("loginExpiresAt")
        if expires:
            try:
                left = (datetime.fromisoformat(str(expires).replace("Z", "+00:00")) - self._now()).total_seconds() / 86400
            except (ValueError, TypeError):
                left = None
            if left is None:
                checks.append(_check("expiry", tr("登录没过期"), None, tr("无法确认登录过期时间。"), level="unknown"))
            elif left < 0:
                checks.append(_check("expiry", tr("登录没过期"), False, tr("登录已经过期。"), tr("在终端运行 `claude`，用 `/login` 重新登录。")))
                return self._report(checks)
            elif left < 7:
                checks.append(_check("expiry", tr("登录没过期"), True, tr("{days} 天后过期。", days=max(1, int(left + 0.999))),
                                     tr("抽空在终端运行 `claude`，用 `/login` 续上。"), level="warning"))
            else:
                checks.append(_check("expiry", tr("登录没过期"), True, ""))
        if call_model:
            checks.append(_signed_out_is_fine(self._call(cli, env), "Claude Code"))
        return self._report(checks)

    def _call(self, cli: Path, env: dict) -> dict:
        """One tiny request, launched exactly like the secretary is (same flags, same connection settings)."""
        self.workspace.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump(self.user.connection_settings(), handle)
            settings_path = handle.name
        # --no-session-persistence: a health check must not leave a session in the user's Claude history.
        argv = [str(cli), "-p", "--output-format", "json", "--max-turns", "1", "--setting-sources", "",
                "--settings", settings_path, "--strict-mcp-config", "--no-session-persistence"]
        if self.user.model():
            argv += ["--model", self.user.model()]
        try:
            result = self.run(argv, input="Reply with the single word OK.", capture_output=True, text=True, timeout=120,
                              env=env, cwd=str(self.workspace))
        except subprocess.TimeoutExpired:
            return _check("model", tr("能调用模型"), False, tr("2 分钟没有回应。"), tr("检查网络或代理，然后点\"重新检查\"。"), failure_category="start_timeout")
        except OSError as error:
            return _check("model", tr("能调用模型"), False, tr("无法启动 claude（{error}）。", error=type(error).__name__), tr("在终端运行 `claude` 试一下。"), failure_category="start_failed")
        finally:
            Path(settings_path).unlink(missing_ok=True)
        try:
            body = json.loads(result.stdout)
        except ValueError:
            body = {}
        if not isinstance(body,dict):body={}
        text = body.get("result") if isinstance(body.get("result"), str) else ""
        if result.returncode == 0 and body.get("is_error") is False and text.strip():
            return _check("model", tr("能调用模型"), True, tr("模型正常回应。"))
        raw = (text or result.stderr or result.stdout or "").strip()
        reason, fix = classify(raw)
        return _check("model", tr("能调用模型"), False, reason + (tr(" 原始信息：{raw}", raw=raw[:300]) if raw else ""), fix, failure_category="unknown")

    def _report(self, checks: list) -> dict:
        failed = next((check for check in checks if check["ok"] is False), None)
        unknown = next((check for check in checks if check["ok"] is None), None)
        model_verified = any(check["id"] == "model" and check["ok"] is True for check in checks)
        blocker = failed or (unknown if not model_verified else None)
        return {"ok": blocker is None, "checks": checks, "checked_at": self._now().isoformat(),
                "summary": None if blocker is None else blocker["detail"], "fix": None if blocker is None else blocker["fix"]}


CODEX_MIN_VERSION = (0, 169, 0)   # hooks, notify and developer_instructions as Attention uses them


class CodexPreflight:
    """The same startup checks for a secretary on Codex: installed, recent enough, logged in, and answering."""

    def __init__(self, user_claude, workspace: Path, run=subprocess.run, clock=None):
        self.user, self.workspace, self.run, self.clock = user_claude, Path(workspace), run, clock

    def _now(self):
        return self.clock.now() if self.clock is not None else datetime.now().astimezone()

    _report = Preflight._report

    def check(self, call_model: bool = False) -> dict:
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
        try:
            login = self.run([str(cli), "login", "status"], capture_output=True, text=True, timeout=30, env=env)
            logged_in = login.returncode == 0 and "logged in" in (login.stdout + login.stderr).lower()
        except (OSError, subprocess.SubprocessError):
            logged_in = False
        if not logged_in and _uses_openai_sign_in(self.user.environment()):
            checks.append(_sign_in_later("Codex"))   # it shows its own sign-in screen in the secretary's tab
            return self._report(checks)
        checks.append(_check("login", tr("已登录"), True, ""))
        if call_model:
            self.workspace.mkdir(parents=True, exist_ok=True)
            try:
                # --ephemeral: a health check must not leave a session in the user's Codex history.
                result = self.run([str(cli), "exec", "--ephemeral", "--skip-git-repo-check", "-c", "check_for_update_on_startup=false",
                                   "Reply with the single word OK."], capture_output=True, text=True, timeout=120, env=env,
                                  cwd=str(self.workspace), stdin=subprocess.DEVNULL)
            except subprocess.TimeoutExpired:
                checks.append(_check("model", tr("能调用模型"), False, tr("2 分钟没有回应。"), tr("检查网络或代理，然后点\"重新检查\"。"), failure_category="start_timeout"))
                return self._report(checks)
            except OSError as error:
                checks.append(_check("model", tr("能调用模型"), False, tr("无法启动 codex（{error}）。", error=type(error).__name__), tr("在终端运行 `codex` 试一下。"), failure_category="start_failed"))
                return self._report(checks)
            if result.returncode == 0 and "ok" in result.stdout.lower():
                checks.append(_check("model", tr("能调用模型"), True, tr("模型正常回应。")))
            else:
                raw = (result.stderr or result.stdout or "").strip()
                reason, fix = classify_for(raw, "codex")
                checks.append(_signed_out_is_fine(_check("model", tr("能调用模型"), False, reason + (tr(" 原始信息：{raw}", raw=raw[-300:]) if raw else ""), fix, failure_category="unknown"), "Codex"))
        return self._report(checks)


def _sign_in_later(tool: str) -> dict:
    return _check("login", tr("已登录"), True, tr("{tool} 还没登录：秘书启动后，在它的终端里按提示登录就行。", tool=tool), level="sign_in")


def _signed_out_is_fine(check: dict, tool: str) -> dict:
    """A model call refused for want of a login is not a startup failure: the user signs in in the secretary's tab."""
    if check["ok"] is False and any(word in check["detail"].lower() for word in ("not logged in", "/login", "codex login", "please log in", "sign in")):
        return _sign_in_later(tool)
    return check


def _uses_openai_sign_in(environment: dict) -> bool:
    """Codex needs `codex login` only with OpenAI's own service; a custom provider (model_provider) brings its own."""
    import tomllib
    home = Path(environment.get("CODEX_HOME") or Path(environment.get("HOME") or Path.home()) / ".codex")
    try:
        provider = tomllib.loads((home / "config.toml").read_text(encoding="utf-8")).get("model_provider")
    except (OSError, ValueError):
        provider = None
    return provider in (None, "", "openai")


class ToolPreflight:
    """Startup checks for whichever tool the secretary runs on (Settings › AI 工具)."""

    def __init__(self, claude, codex, tool_of):
        self.claude, self.codex, self.tool_of = claude, codex, tool_of

    def check(self, call_model: bool = False) -> dict:
        return (self.codex if self.tool_of() == "codex" else self.claude).check(call_model)

    def check_tool(self, tool: str) -> dict:
        """Before switching to `tool`: it is there, recent enough, and can start (no model call)."""
        return (self.codex if tool == "codex" else self.claude).check(False)
