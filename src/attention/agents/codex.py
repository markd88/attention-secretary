"""Task sessions on Codex: started in a Host-owned terminal the way the user's own `codex` starts.

What Attention needs from a session, and how Codex provides it (checked against codex-cli 0.169):
- the turn ended → `notify` (runs a program with the turn's JSON, including the session's `thread-id`).
- the turn failed → nothing is run; its session record says so, with the reason (see `failed_turns`).
  Command-line hooks would need the user's review every launch, so they are not used.
- Attention's reporting tools → an MCP server given with `-c mcp_servers.<name>=…`, its tools pre-approved.
- the secretary's brief, kept off the screen → `developer_instructions`.
- the same session later → `codex resume <thread-id>`.
- Codex asks the terminal for its colours before it starts; the Host answers (see TERMINAL_QUERIES), because no
  window may be attached when the secretary starts a task in the background.
"""
from __future__ import annotations

import json
import os
import re
import shlex
from datetime import datetime
from pathlib import Path

CODEX = "codex"
SYSTEM_APPLICATIONS = Path("/Applications")
# Terminal queries Codex waits on, and the answers a dark terminal like Attention's gives.
TERMINAL_QUERIES = (
    (b"\x1b]10;?", b"\x1b]10;rgb:e8e8/e6e6/dfdf\x1b\\"),   # foreground colour
    (b"\x1b]11;?", b"\x1b]11;rgb:1e1e/1f1f/1c1c\x1b\\"),   # background colour
    (b"\x1b[?u", b"\x1b[?0u"),                             # keyboard protocol: none
)
SESSION_ID = re.compile(r"[0-9A-Za-z-]{8,64}")

EXECUTOR_NOTE = (
    "You were started by the user's Attention secretary to work on one task; the user usually takes over this session "
    "and talks to you directly. Use the report_progress tool to tell the secretary about key progress, blockers and "
    "the result. Don't make outward actions (sending, publishing, pushing, deploying) without the user's say-so in this "
    "session. For an internal secretary progress request, reply with reply_execution_progress using its request_id; "
    "a status question does not authorize new work. Messages that start with 📋 come from Attention, not the user.")


def find(environment: dict) -> Path | None:
    """The `codex` the user's Terminal would run, from the login shell's PATH."""
    home = Path(environment.get("HOME") or Path.home())
    directories = [Path(p) for p in environment.get("PATH", "").split(":") if p]
    bundled = Path("ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS")
    for directory in [*directories, home / ".local/bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin"),
                      home / "Applications" / bundled, SYSTEM_APPLICATIONS / bundled]:
        candidate = directory / CODEX
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def session_file(environment: dict, session_id: str) -> Path | None:
    """Codex keeps each session as ~/.codex/sessions/YYYY/MM/DD/rollout-…-<id>.jsonl."""
    if not SESSION_ID.fullmatch(session_id or ""):
        return None
    return next(iter(sorted(sessions_dir(environment).glob(f"*/*/*/rollout-*-{session_id}.jsonl"))), None)


def sessions_dir(environment: dict) -> Path:
    return Path(environment.get("CODEX_HOME") or Path(environment.get("HOME") or Path.home()) / ".codex") / "sessions"


def _when(text) -> float:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _was_told(record: Path, words: str) -> bool:
    """The session was given these words: its record keeps each message as its own block of text."""
    wanted = " ".join(words.split())[:400]
    try:
        with record.open(encoding="utf-8", errors="replace") as lines:
            for _, line in zip(range(60), lines):
                if '"user"' not in line:
                    continue
                try:
                    content = json.loads(line)["payload"].get("content")
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
                for block in content if isinstance(content, list) else []:
                    if isinstance(block, dict) and " ".join(str(block.get("text") or "").split())[:400] == wanted:
                        return True
    except OSError:
        pass
    return False


def new_session(environment: dict, cwd: Path, since: float, taken=(), words: str | None = None) -> Path | None:
    """The record of the session just started in `cwd`, before anything has told us its ID: the one that was given
    `words`. Being the only one isn't enough, since the user may have just opened their own there. None when there
    isn't exactly one: a wrong guess would tie a task to somebody else's session."""
    found = []
    days = sorted(sessions_dir(environment).glob("*/*/*"))[-3:]    # only the latest days: sessions are many
    for path in (path for day in days for path in day.glob("rollout-*.jsonl")):
        try:
            if path.stat().st_mtime < since:
                continue
            with path.open(encoding="utf-8", errors="replace") as record:
                first = json.loads(record.readline())
        except (OSError, ValueError):
            continue
        meta = first.get("payload") if isinstance(first, dict) and first.get("type") == "session_meta" else None
        # The terminal app writes "cli" or "vscode" here; a subagent's is an object, and `codex exec` isn't a window.
        if (isinstance(meta, dict) and isinstance(meta.get("source"), str) and meta["source"] != "exec" and meta.get("id") not in taken
                and _when(meta.get("timestamp")) >= since
                and os.path.realpath(str(meta.get("cwd"))) == os.path.realpath(cwd)
                and (words is None or _was_told(path, words))):
            found.append(path)
    return found[0] if len(found) == 1 else None


def session_id_of(record: Path) -> str | None:
    match = re.search(r"([0-9a-f]{8}-[0-9a-f-]{27})$", Path(record).stem)
    return match.group(1) if match else None


def turn_open(record: Path) -> bool | None:
    """Whether Codex is still on a turn, from the last start or end in its record. None when it says neither."""
    try:
        with Path(record).open("rb") as source:
            size = source.seek(0, os.SEEK_END)
            source.seek(max(0, size - 8 * 1024 * 1024))
            lines = source.read().splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        if b'"task_started"' in line or b'"task_complete"' in line or b'"turn_aborted"' in line:
            try:
                entry = json.loads(line)
                kind = entry["payload"].get("type") if entry.get("type") == "event_msg" else None
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            if kind in ("task_started", "task_complete", "turn_aborted"):
                return kind == "task_started"
    return None


def failed_turns(record: Path, offset: int) -> tuple[list[dict], int]:
    """Turns that ended in an error, from what Codex added to its session record since `offset`, and the new offset.
    Codex runs no Stop hook and no `notify` for them, and what it shows on screen varies with the error."""
    try:
        with Path(record).open("rb") as source:
            source.seek(offset)
            data = source.read()
    except OSError:
        return [], offset
    complete = data.rfind(b"\n") + 1      # a line still being written is read next time
    out = []
    for line in data[:complete].splitlines():
        if b'"task_complete"' not in line:
            continue
        try:
            entry = json.loads(line)
            turn = entry["payload"]
            error = turn.get("error") if entry.get("type") == "event_msg" and turn.get("type") == "task_complete" else None
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        if isinstance(error, dict):
            out.append({"turn_id": turn.get("turn_id"), "at": _when(entry.get("timestamp")),
                        "message": str(error.get("message") or ""), "signed_out": _signed_out(error.get("codex_error_info"))})
    return out, offset + complete


def _signed_out(info) -> bool:
    """Codex's own label: "unauthorized", or a request turned down with 401."""
    return info == "unauthorized" or (isinstance(info, dict) and any(
        isinstance(detail, dict) and detail.get("http_status_code") == 401 for detail in info.values()))


def _toml(value) -> str:
    """An inline TOML value for `-c key=value` (JSON strings are valid TOML basic strings)."""
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_toml(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(f"{key if re.fullmatch(r'[A-Za-z0-9_-]+', str(key)) else json.dumps(str(key))}={_toml(item)}"
                              for key, item in value.items()) + "}"
    return str(value)


def notify_script(hook_file: Path) -> Path:
    """`notify` passes the turn's JSON as the first argument; append it to the session's hook log as one line."""
    script = hook_file.with_suffix(".notify.sh")
    script.write_text("#!/bin/sh\nprintf '%s\\n' \"$1\" >> " + shlex.quote(str(hook_file)) + "\n", encoding="utf-8")
    script.chmod(0o700)
    return script


def hook_wrapper(root: Path) -> Path:
    """One fixed hook command for every Codex session Attention starts. Codex asks the user to trust a hook the first
    time it sees its command and remembers that by command, so the command must never change; which session it serves
    comes from ATTENTION_HOOK_FILE. Outside Attention's sessions it does nothing."""
    import sys
    if getattr(sys, "frozen", False):
        backend = [sys.executable, "terminal-hook", "--hook-file"]
    else:
        backend = [sys.executable, "-I", str(Path(__file__).with_name("terminal_hook.py"))]
    script = Path(root) / "bin" / "codex-hook"
    script.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    body = '#!/bin/sh\n[ -n "$ATTENTION_HOOK_FILE" ] || exit 0\nexec ' + shlex.join(backend) + ' "$ATTENTION_HOOK_FILE"\n'
    if not script.is_file() or script.read_text(encoding="utf-8") != body:
        script.write_text(body, encoding="utf-8")
    script.chmod(0o700)
    return script


HOOK_EVENTS = ("UserPromptSubmit", "Stop")


def hook_settings(command: Path) -> list[str]:
    """`-c` overrides adding Attention's two hooks (a turn started / ended) to one Codex session."""
    out = []
    for event in HOOK_EVENTS:
        out += ["-c", f"hooks.{event}=" + _toml([{"hooks": [{"type": "command", "command": str(command)}]}])]
    return out


def argv(cli: Path, cwd: Path, mcp_config: Path, hook_file: Path, *, session_id: str | None = None,
         instructions: str = "", prompt: str = "", project: bool = False, hooks: Path | None = None,
         note: str | None = None, skills_off: list[str] | tuple = ()) -> list[str]:
    """The command line for one task session. In a project folder the user's own approval and sandbox settings apply;
    elsewhere (Attention's working folder) it runs without asking, like the Claude executors there."""
    servers = json.loads(Path(mcp_config).read_text(encoding="utf-8")).get("mcpServers", {})
    command = [str(cli)]
    if session_id:
        if not SESSION_ID.fullmatch(session_id):
            raise ValueError("Not a Codex session ID")
        command += ["resume", session_id]
    command += ["-C", str(cwd), "--no-alt-screen", "-c", "notify=" + _toml([str(notify_script(hook_file))]),
                # Its "update now?" menu would sit in front of the session, and a message typed in by the secretary
                # would pick its first choice (an npm install). Updating Codex stays the user's call.
                "-c", "check_for_update_on_startup=false",
                # Many projects only have Claude's CLAUDE.md; Codex reads it when there is no AGENTS.md.
                "-c", "project_doc_fallback_filenames=" + _toml(["CLAUDE.md"])]
    for name, server in servers.items():
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
            continue
        if server.get("command"):
            entry = {"command": server["command"], "args": list(server.get("args", []))}
            if isinstance(server.get("env"), dict) and server["env"]:
                entry["env"] = {str(k): str(v) for k, v in server["env"].items()}
        elif server.get("url"):          # an HTTP MCP server the user chose for the secretary
            entry = {"url": server["url"]}
            if isinstance(server.get("headers"), dict) and server["headers"]:
                entry["http_headers"] = {str(k): str(v) for k, v in server["headers"].items()}
        else:
            continue
        entry["default_tools_approval_mode"] = "approve"
        command += ["-c", f"mcp_servers.{name}=" + _toml(entry)]
    if skills_off:  # Skills of the user's Codex not meant for this session; their own config stays as it is
        command += ["-c", "skills.config=" + _toml([{"path": str(path), "enabled": False} for path in skills_off])]
    if hooks is not None:
        command += hook_settings(hooks)
    note = (EXECUTOR_NOTE if note is None else note) + ("\n\n" + instructions.strip() if instructions.strip() else "")
    command += ["-c", "developer_instructions=" + _toml(note)]
    if not project:
        command += ["--dangerously-bypass-approvals-and-sandbox"]
    if prompt:
        command.append(prompt)
    return command


def turn_ended(payload: dict) -> dict | None:
    """A `notify` line as the Stop hook record the terminal manager already understands."""
    if payload.get("type") != "agent-turn-complete":
        return None
    return {"hook_event_name": "Stop", "session_id": payload.get("thread-id"), "turn_id": payload.get("turn-id")}


SIGN_IN = re.compile(r"Sign in with ChatGPT|Sign in with Device Code")
REVIEW = re.compile(r"Hooks need review.{0,40}?(\d+) hooks? (?:is|are) new or changed", re.S)


def trust_own_hooks(cli: Path, workspace: Path, hooks: Path, env: dict, timeout: float = 60.0) -> str:
    """Let Codex trust Attention's own two hooks, once, in a throwaway session in Attention's own folder.

    Codex shows "Hooks need review" for hooks it hasn't seen. Attention picks "Trust all and continue" only when the
    review lists exactly its own hooks; if the user has other unreviewed hooks, it leaves the choice to them.
    Returns "trusted" (already, or just now), "needs_user", "needs_login" (Codex shows its sign-in screen first:
    the user signs in in the secretary's tab, and this runs again after), or "failed"."""
    import fcntl, select, signal, struct, subprocess, termios, time
    master, slave = os.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))

    def controlling_tty():
        os.setsid()
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)

    command = [str(cli), "-C", str(workspace), "--no-alt-screen", "-c", "check_for_update_on_startup=false", *hook_settings(hooks)]
    try:
        process = subprocess.Popen(command, cwd=workspace, env={**env, "TERM": "xterm-256color"}, stdin=slave, stdout=slave,
                                   stderr=slave, preexec_fn=controlling_tty, close_fds=True)
    except OSError:
        os.close(slave); os.close(master)
        return "failed"
    os.close(slave)
    os.set_blocking(master, False)
    seen, result, end, chose, ready = b"", "failed", time.monotonic() + timeout, None, None
    try:
        while time.monotonic() < end:
            select.select([master], [], [], 0.2)
            try:
                chunk = os.read(master, 65536)
            except OSError:
                chunk = b""
            seen = (seen + chunk)[-20000:]
            for query, answer in TERMINAL_QUERIES:
                for _ in range(chunk.count(query)):
                    os.write(master, answer)
            text = " ".join(re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(\x07|\x1b\\)|\x1b.", " ",
                                   seen.decode("utf-8", "replace")).split())
            if SIGN_IN.search(text):
                result = "needs_login"
                break
            review = REVIEW.search(text)
            if review and chose is None:
                if int(review.group(1)) != len(HOOK_EVENTS):
                    result = "needs_user"      # the user's own unreviewed hooks are on the list too: theirs to decide
                    break
                time.sleep(0.4)
                os.write(master, b"\x1b[B")    # "2. Trust all and continue"
                time.sleep(0.3)
                os.write(master, b"\r")
                chose = time.monotonic()
            elif "Ask Codex to do anything" in text:
                # The input box is drawn before any review menu: only a quiet few seconds without one means trusted.
                ready = ready or time.monotonic()
                if time.monotonic() - max(ready, chose or 0) > 3.0:
                    result = "trusted"
                    break
    finally:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except OSError:
            pass
        try:
            process.wait(timeout=5)
        except Exception:
            pass
        os.close(master)
    return result
