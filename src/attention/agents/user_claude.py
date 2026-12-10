"""Start Claude the way the user's Terminal does.

The baseline promise: if `claude` works in the user's Terminal, Attention's agents start too. So agents use the
same `claude` binary, the same default config directory (the login lives in the macOS Keychain, keyed to that
directory), and the login shell's environment (PATH, proxies, API keys exported in shell startup files).

Agents still skip the user's settings files (`--setting-sources ""`) so personal hooks, plugins and CLAUDE.md don't
leak into the secretary. Only connection settings are carried over: the settings `env` block, `apiKeyHelper`, the
AWS credential helpers and the chosen `model`. Nothing here is written to disk; credentials stay in memory and in
the child process environment, as they would in a Terminal.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import time

ENV_MARK, CLI_MARK = "__ATTENTION_ENV__", "__ATTENTION_CLAUDE__"
# Settings that decide how Claude connects; everything else in the user's settings stays out of agent sessions.
CONNECTION_SETTINGS = ("apiKeyHelper", "awsAuthRefresh", "awsCredentialExport", "model")
# Shell bookkeeping and variables a parent Claude session would leak into a child: never passed on.
NOISE = {"PWD", "OLDPWD", "SHLVL", "_", "TERM", "TERM_PROGRAM", "TERM_PROGRAM_VERSION", "TERM_SESSION_ID", "COLORTERM",
         "CLAUDECODE", "CLAUDE_PID", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SSE_PORT", "CLAUDE_CODE_SESSION_ID",
         "CLAUDE_CODE_HOST_SESSION_ID", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_MESSAGING_SOCKET",
         "CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_CODE_SESSION_ATTENDED", "CLAUDE_CODE_EXECPATH"}
NOISE_PREFIXES = ("ITERM_", "CLAUDE_AGENT_SDK_", "CLAUDE_CODE_DESKTOP_", "VSCODE_", "__CF")
FALLBACK_PATHS = ("~/.local/bin", "~/.claude/local", "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin")
SYSTEM_BIN_DIRS = (Path("/opt/homebrew/bin"), Path("/usr/local/bin"))
CACHE_SECONDS = 300


def _desktop_cli(home: Path, env: dict) -> Path | None:
    """Desktop downloads versioned CLI bundles and can retain a fixed copy during updates."""
    from attention.agents.tool_health import runs

    support = home / "Library/Application Support/Claude"
    bundle = "claude.app/Contents/MacOS/claude"
    versions = [path for path in (support / "claude-code").glob("*")
                if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", path.name)]
    candidates = [cli for path in sorted(versions, key=lambda p: tuple(map(int, p.name.split("."))), reverse=True)
                  for cli in sorted(path.glob("*/" + bundle))]
    candidates.extend(sorted((support / "claude-code-fixed").glob("*/" + bundle)))
    return next((cli for cli in candidates if cli.is_file() and os.access(cli, os.X_OK) and runs(cli, env)), None)


class UserClaude:
    def __init__(self, shell: str | None = None, run=subprocess.run, base_env: dict | None = None, timeout: float = 20,
                 use_shell: bool = True):
        self.base_env = dict(os.environ if base_env is None else base_env)
        self.use_shell = use_shell  # off: use this process's own environment (tests, development)
        self.shell = shell or self.base_env.get("SHELL") or "/bin/zsh"
        self.run, self.timeout = run, timeout
        self._env: dict | None = None
        self._cli: Path | None = None
        self._loaded_at = 0.0
        self.shell_error: str | None = None
        self.discovery_source = None

    def discovery(self):
        self._load()
        home = Path(self.base_env.get("HOME") or Path.home())
        desktop = any((root / "Claude.app").is_dir() for root in (Path("/Applications"), home / "Applications"))
        return {"source": self.discovery_source, "desktop_present": desktop,
                "cli_available": self._cli is not None, "shell_error": self.shell_error}

    def refresh(self) -> None:
        self._env, self._cli, self._loaded_at = None, None, 0.0

    def _load(self) -> None:
        if self._env is not None and time.monotonic() - self._loaded_at < CACHE_SECONDS:
            return
        env, cli = None, None
        if not self.use_shell:
            self._env = {k: v for k, v in self.base_env.items() if k not in NOISE and not k.startswith(NOISE_PREFIXES)}
            self._cli, self._loaded_at = None, time.monotonic()
            for directory in self._env.get("PATH", "").split(":"):
                candidate = Path(directory) / "claude"
                if directory and candidate.is_file() and os.access(candidate, os.X_OK):
                    self._cli = candidate
                    break
            return
        script = f"printf '\\n{ENV_MARK}\\n'; env -0; printf '\\n{CLI_MARK}\\n'; command -v claude"
        try:
            # A login, interactive shell reads the same startup files a new Terminal window does.
            result = self.run([self.shell, "-l", "-i", "-c", script], capture_output=True, stdin=subprocess.DEVNULL,
                              timeout=self.timeout, env={k: v for k, v in self.base_env.items() if k in ("HOME", "USER", "LOGNAME", "SHELL", "LANG", "PATH", "TMPDIR")})
            out = result.stdout.decode("utf-8", "replace") if isinstance(result.stdout, bytes) else result.stdout
            if ENV_MARK in out and CLI_MARK in out:
                block, tail = out.split(ENV_MARK, 1)[1].split(CLI_MARK, 1)
                env = dict(item.split("=", 1) for item in block.strip("\n").split("\0") if "=" in item)
                found = tail.strip().splitlines()
                cli = Path(found[-1]) if found and found[-1].startswith("/") else None
                self.shell_error = None
            else:
                self.shell_error = "登录终端没有返回环境信息"
        except (OSError, subprocess.SubprocessError) as error:
            self.shell_error = "无法运行登录终端"
        if env is None:
            env = dict(self.base_env)
            env["PATH"] = ":".join([str(Path(p).expanduser()) for p in FALLBACK_PATHS] + [env.get("PATH", "")])
        if cli is not None and (not cli.is_file() or not os.access(cli, os.X_OK)):
            cli = None
        self.discovery_source = "login_shell" if cli else None
        if cli is None:
            home = Path(env.get("HOME") or self.base_env.get("HOME") or Path.home())
            directories = [Path(p) for p in env.get("PATH", "").split(":") if p]
            common = [home / ".local/bin", home / ".claude/local", *SYSTEM_BIN_DIRS]
            for directory in [*directories, *common]:
                candidate = directory / "claude"
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    cli = candidate
                    self.discovery_source = "path" if directory in directories else "known_location"
                    break
            if cli is None:
                cli = _desktop_cli(home, env)
                if cli is not None:
                    self.discovery_source = "desktop"
        self._env = {k: v for k, v in env.items() if k not in NOISE and not k.startswith(NOISE_PREFIXES)}
        self._cli = cli
        self._loaded_at = time.monotonic()

    def environment(self) -> dict:
        """The login shell's environment, cleaned of shell bookkeeping."""
        self._load()
        return dict(self._env)

    def cli_path(self) -> Path | None:
        self._load()
        return self._cli

    def config_dir(self) -> Path:
        configured = self.environment().get("CLAUDE_CONFIG_DIR")
        home = Path(self.environment().get("HOME") or Path.home())
        return Path(configured).expanduser() if configured else home / ".claude"

    def user_settings(self) -> dict:
        """The connection-relevant parts of the user's Claude settings (settings.json, then settings.local.json)."""
        merged: dict = {"env": {}}
        for name in ("settings.json", "settings.local.json"):
            path = self.config_dir() / name
            try:
                data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
            except (OSError, ValueError):
                continue
            if isinstance(data.get("env"), dict):
                merged["env"].update({str(k): str(v) for k, v in data["env"].items()})
            for key in CONNECTION_SETTINGS:
                if key in data:
                    merged[key] = data[key]
        return merged

    def launch_env(self, overrides: dict | None = None) -> dict:
        """What `claude` sees when started from a new Terminal window: shell environment plus the settings env block."""
        env = self.environment()
        env.update(self.user_settings()["env"])
        env.update(overrides or {})
        return env

    def connection_settings(self) -> dict:
        """Settings to pass with `--settings` so the skipped user settings don't take the connection with them."""
        settings = self.user_settings()
        return {key: settings[key] for key in CONNECTION_SETTINGS if key in settings and key != "model"}

    def model(self) -> str | None:
        value = self.user_settings().get("model")
        return value if isinstance(value, str) and value else None

    def session_file(self, session_id: str) -> Path | None:
        for path in (self.config_dir() / "projects").glob(f"*/{session_id}.jsonl"):
            return path
        return None


def project_key(cwd: Path) -> str:
    """Claude Code's folder name for a working directory under `projects/`."""
    return "".join(ch if ch.isalnum() else "-" for ch in str(cwd))
