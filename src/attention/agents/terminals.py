"""Every agent is a Claude session in a Host-owned terminal.

The Host only opens terminals, keeps their leases alive, learns from the Stop hook when a session is idle,
and types queued events into an idle session. It never interprets what the agents say.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta
import fcntl
import json
import os
from pathlib import Path
import re
import select
import shlex
import signal
import struct
import subprocess
import termios
import time
from uuid import uuid4

from attention.eventlog import of as events_of
from attention.contracts import RunContext, RunRequest
from attention.runtime.store import encode
from attention.runtime.task_messages import TaskMessages

BUFFER_LIMIT = 512 * 1024
# Sessions Attention starts never update the CLI behind the user's back (Claude Code otherwise updates itself in the
# background; Codex's update menu is turned off where it starts). Updating stays the user's call, in their Terminal.
NO_SELF_UPDATE = {"DISABLE_AUTOUPDATER": "1"}
LINKED_SESSION_NOTE = (
    "The user linked this session to a task their Attention secretary tracks. When something worth knowing happens "
    "(a milestone, a blocker, a result, a change of direction), tell the secretary with the report_progress tool: a "
    "short summary and the next step. Report key progress only, not every step. A report is not user approval.")
PRINT_ONLY_FLAGS = {"-p", "--verbose", "--include-partial-messages"}
PRINT_ONLY_OPTIONS = {"--output-format", "--max-turns"}
# Claude's folder-trust question, matched on screen text with escapes and spaces removed (wording varies by version).
CODEX_ERROR = re.compile(r"■\s*(?:unexpected status \d{3}|stream (?:error|disconnected)|error sending request|"
                         r"You['’]ve hit your usage limit|We['’]re currently experiencing high demand|Your access token could not be refreshed|"
                         r"Quota exceeded|exceeded retry limit)[^\r\n]{0,240}", re.I)
INTERRUPTED = re.compile(r"Interrupted·Whatshould|Conversationinterrupted", re.I)  # Claude Code / Codex after Esc, spaces removed
TRUST_QUESTION = re.compile(r"Quicksafetycheck|Itrustthisfolder|Doyoutrustthefiles|Doyoutrustthecontentsofthis(?:directory|folder)|Trustthisfolder\?|Hooksneedreview", re.I)
# The tool's own sign-in menu: the user chooses right there, and nothing may be typed into it.
# With its numbered choices, not just its words, which a conversation may well contain.
LOGIN_MENU = re.compile(r"\d\.(?:SigninwithChatGPT|SigninwithDeviceCode)|Selectloginmethod:?.{0,20}\d\.", re.I)
UNDER_INPUT = re.compile(r"shift\+tabtocycle|\?forshortcuts", re.I)   # drawn under Claude's input box, so no menu is open
LOGIN_CLOSED = re.compile(r"Loginsuccessful|Logininterrupted", re.I)
LOGIN_DONE = re.compile(r"Loginsuccessful", re.I)
AT_INPUT = re.compile(r"AskCodextodoanything|\?forshortcuts", re.I)
SIGNED_OUT_FOOTER = re.compile(r"Notloggedin·Run/login", re.I)   # under Claude's input box while signed out
# An expired login is never read from the screen: "Please run /login" stays in the conversation after the user signs in
# again and comes back with every redraw. Claude names the reason when it reports the failed turn (StopFailure).
LOGIN_ERROR = "authentication_failed"
CODEX_SIGNED_OUT = re.compile(r"^■\s*(?:unexpected status 401|Your access token could not be refreshed)", re.I)   # when its record is silent
LOGIN_RETRY = 600.0   # seconds a signed-out session is left alone before a waiting message is tried again
MENU_AFTER_COMMAND = 10.0   # once a session has answered, the menu only opens after the user's /login (or right after another /command)
SECRETARY = "secretary"
SUBMIT_GRACE = 15.0   # after an Enter on some text, wait this long for the turn to start before the draft counts as gone
_NOT_TYPED = re.compile(rb"\x1b\[[0-9;?<>]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1bO.|\x1b")
_PASTE = re.compile(rb"\x1b\[200~(.*?)\x1b\[201~", re.S)
_HISTORY = re.compile(rb"\x1b\[[AB]|\x1bO[AB]")
# Keys that empty part or all of the input box, read before escape sequences are stripped: Esc Esc (Claude Code clears
# its input), Option-Backspace (delete a word, like Ctrl-W). Ambiguous ones (Ctrl-K, forward delete, which depend on
# where the cursor is) aren't guessed: a draft wrongly thought gone would get a Host message typed into it.
_CLEAR_INPUT, _DELETE_WORD = b"\x1d", b"\x17"
_EDIT_KEYS = re.compile(rb"\x1b\x1b|\x1b\x7f")
# Not typing: what the terminal sends by itself (focus in/out, device attributes, cursor position, mode reports,
# colour (OSC) replies, its version (DCS), window size reports) and mouse reports (scrolling, clicking, moving).
_TERMINAL_REPLIES = re.compile(rb"(?:\x1b\[[IO]|\x1b\[[?>][0-9;]*c|\x1b\[[0-9]+;[0-9]+R|\x1b\[\??[0-9]+;[0-9]+\$y"
                               rb"|\x1b\][0-9]+;[^\x07\x1b]*(?:\x07|\x1b\\)|\x1bP[>!]\|[^\x1b]*\x1b\\|\x1b\[[0-9;]+t"
                               rb"|\x1b\[<[0-9]+;[0-9]+;[0-9]+[Mm])+")


def _menu_open(terminal) -> bool:
    """The tool's sign-in menu is on screen (being signed out without it only holds messages for a while)."""
    return getattr(terminal, "awaiting_login", False) and terminal.login_retry_at == float("inf")


def _pressed_enter(data: bytes) -> bool:
    """An Enter, not a line break inside pasted text."""
    return b"\r" in _PASTE.sub(b"", data)


def _track_draft(terminal, data: bytes) -> None:
    """Follow what the user has typed into the input box, so a Host message never lands in an unsent draft, while
    focus reports, arrow keys and other terminal traffic don't count as a draft (they used to, and then it never
    cleared). Text recalled with Up/Down counts as a draft until Enter, Ctrl-C or Ctrl-U."""
    pasted = _PASTE.sub(lambda m: m.group(1).replace(b"\r", b" ").replace(b"\n", b" "), data)
    draft = getattr(terminal, "draft", "") or ("\x00" if _HISTORY.search(pasted) else "")
    clear = _CLEAR_INPUT if getattr(terminal, "tool", "claude") == "claude" else b""
    pasted = _EDIT_KEYS.sub(lambda m: clear if m.group(0) == b"\x1b\x1b" else _DELETE_WORD, pasted)
    for ch in _NOT_TYPED.sub(b"", pasted).decode("utf-8", "replace"):
        if ch in "\r\n":
            if draft.strip():
                terminal.submitted_at = time.time()
                terminal.sent_draft = draft   # what that Enter sent, for a tool with no submit hook
                if draft.lstrip().startswith("/login"):
                    terminal.login_asked = True   # typed during a turn, it only opens its menu when that turn ends
            draft = ""
        elif ch in "\x7f\b":
            draft = draft[:-1]
        elif ch in "\x03\x15\x1d":   # Ctrl-C, Ctrl-U, Esc Esc
            draft = ""
        elif ch == "\x17":         # Ctrl-W, Option-Backspace: the last word and the spaces after it
            draft = draft.rstrip(" ")
            draft = draft[:len(draft) - len(draft.split(" ")[-1])]
        elif ch >= " ":
            draft += ch
    terminal.draft = draft[-8000:]   # long enough to still hold the start of a long answer
    terminal.user_draft_pending = bool(terminal.draft.strip()) or time.time() - getattr(terminal, "submitted_at", 0.0) < SUBMIT_GRACE


def _private_json(path: Path, value):
    path.write_text(json.dumps(value), encoding="utf-8")
    path.chmod(0o600)


class Terminal:
    def __init__(self, key, title, request, process, master, hook_file, config_dir):
        self.key, self.title, self.request = key, title, request
        self.tool = getattr(request, "tool", "claude") if request is not None else "claude"  # claude | codex
        # Claude stopped mid-turn for the user (a question menu, a permission prompt): its Notification hook says so.
        # Until the user answers, this terminal isn't working, it is waiting for them.
        self.waiting_on_user = False
        self.typed = ""  # Codex: text typed since the last Enter (it has no submit hook to say a turn began)
        self.error_tail = b""  # Codex: the end of the last read, for a ■ error line split between reads
        self.codex_hooks = False  # Codex with Attention's trusted hooks: handled exactly like Claude
        self.last_turn = None  # a turn's end can arrive twice on Codex (hook and notify): count it once
        self.process, self.master = process, master
        self.hook_file, self.hook_offset = hook_file, 0
        self.config_dir = config_dir
        self.buffer, self.base = bytearray(), 0
        self.idle, self.opened_at, self.last_user_input = False, time.time(), 0.0
        self.session_id = request.session_id if request is not None else None
        self.queue: list = []  # text, or (screen line, hidden note) for Host messages shown as one short line
        self.arriving: tuple = ()  # saved task messages typed in (or given at launch), until the turn they start begins
        self.exit_code = None
        self.turns = 0
        self.prompted = False  # has anyone (user or Host) submitted a message yet
        self.failures = 0  # turns in a row that ended on a model-service error (reset by a normal end)
        self.codex_env, self.cwd = None, None  # Codex: where it keeps its sessions, and the folder this one works in
        self.codex_record, self.codex_offset, self.codex_looked_at = None, 0, 0.0   # its own session record, read up to here
        self.screen_error = None  # (text, when): an error line on screen its record should confirm
        self.failed_at = 0.0  # when a turn last counted as failed
        self.sent_at = 0.0  # when something was last sent to it: an error from before that is about an earlier turn
        self.first_words = None  # the first thing said here, by which its record is told from others in the folder
        self.answers: list[str] = []  # events of question cards this turn's message answered, until the turn is over
        self.login_asked = False  # the user sent /login and its menu hasn't shown yet
        self.ended_early = False  # the turn for the last submission already failed before its start was read
        self.inflight: list[str] = []  # event IDs typed in, finished only when the Stop hook confirms the turn
        self.injected: list[str] = []  # Host-typed texts (whitespace-normalized) not yet seen as a submitted prompt
        self.awaiting_trust = False  # Claude is asking whether to trust this folder: only the user answers that
        self.awaiting_login = False  # the tool's sign-in screen is showing: the user signs in, Attention waits
        self.login_retry_at = float("inf")  # while awaiting_login: hold Host messages until then (menu open: for good)
        self.login_failed = False  # signed out as far as known, whether or not the sign-in menu is open
        self.answered = False  # a turn ended normally here, so this session was signed in
        self.signed_in_here = False  # the user signed in on this terminal's sign-in screen
        self._tail = ""  # recent screen text without escapes or spaces, for spotting that question
        self.host_delivery_id = None  # exact note receipt; never inferred from a JSON substring
        self.delivery_id = None  # durable inbox batch, distinct from the note's hook receipt
        self.awaiting_submit, self.submit_deadline, self.submit_retries = False, 0.0, 0
        self.last_activity = time.time()
        self.pending_close = False  # the secretary asked to close; done once idle and the user is not typing
        self.user_engaged = False  # the user sent a message here: only long inactivity closes it
        self.user_draft_pending=False  # never inject a Host prompt into an unsent user draft
        self.draft = ""             # what the user has typed into the input since their last Enter (see _track_draft)
        self.submitted_at = 0.0     # when the user last pressed Enter on some text
        self.closing_since = None  # asked to exit; poll() finishes it once the process is gone
        self.retry_after = 0.0  # after a failed turn, Host messages wait until then
        self.last_hook_at = time.time()  # the last line its hooks wrote
        self.fallback_checked_at = 0.0   # the last look at Claude's own record for a turn its hook never reported
        self.skip_late_stop = False      # that turn was ended from the record: its hook may still report it, once
        self.transcript = None           # Claude's own record of this session, once found

    @property
    def run_id(self):
        return self.request.run_id if self.request is not None else "user-session:" + self.key

    @property
    def role(self):
        return self.request.role if self.request is not None else "user"

    def alive(self):
        return self.process is not None and self.closing_since is None and self.process.poll() is None


# Claude Code submits "a background command finished" through the same hook as a typed message.
_NOTICE = re.compile(r"<task-notification>.*?</task-notification>", re.S)


def _own_words(prompt) -> str:
    """A submitted prompt without Claude Code's own background notices: empty when the user wrote none of it."""
    return _NOTICE.sub("", prompt).strip() if isinstance(prompt, str) else ""


class TerminalManager:
    def __init__(self, host):
        self.host = host
        from attention.runtime.terminal_deliveries import TerminalDeliveries
        self.deliveries = TerminalDeliveries(host.store)
        self.messages = TaskMessages(host.store)
        self.terminals: dict[str, Terminal] = {}
        self.startup_grace = 3.0
        self.exit_grace = 3.0  # seconds a closing Claude gets before it is killed
        self.failure_pause = 60.0  # seconds Host messages wait after a turn failed on a model-service error
        self.typing_grace = 5.0
        self.submit_timeout = 3.0  # no UserPromptSubmit hook this long after Enter: press Enter again
        self.close_grace = 120.0  # a requested close waits until the user has not typed for this long
        self.idle_reclaim = 2 * 3600.0  # an executor idle this long is closed; its session stays resumable
        self.submit_retries = 3
        self.on_turn_end = None  # callback(terminal, hook_payload)
        self.on_turn_failure = None  # callback(terminal, error_text): a turn ended on a model-service error
        self.last_secretary_start = 0.0
        self.user_claude_dir: Path | None = None  # where the user's own Claude sessions live (None: as in Terminal)

    # ---- capability -------------------------------------------------------------------------------
    def available(self) -> bool:
        adapter = self.host.adapter
        return hasattr(adapter, "build_launch") and getattr(adapter, "profile", None) is not None

    def get(self, key):
        terminal = self.terminals.get(key)
        return terminal if terminal and terminal.alive() else None

    def listing(self):
        self.poll()
        # A freshly opened session waiting at its prompt is idle too, not "working".
        return [{"key": t.key, "title": t.title, "open": t.alive(), "idle": t.idle or not t.prompted, "waiting_on_user": t.waiting_on_user, "session_id": t.session_id,
                 "role": t.role, "run_id":t.run_id,"user_draft_pending":t.user_draft_pending,"user_typing":bool(getattr(t,"draft","").strip()),"awaiting_submit":t.awaiting_submit,
                 "queued": len(t.queue), "awaiting_trust": t.awaiting_trust, "awaiting_login": t.awaiting_login, "tool": t.tool} for t in self.terminals.values()]

    # ---- opening ----------------------------------------------------------------------------------
    def open(self, key, title, request: RunRequest, first_message: str | None = None, user_initiated=False) -> Terminal:
        self._settle_closing(key)
        existing = self.get(key)
        if existing:
            if first_message:
                existing.queue.append(first_message)
            return existing
        supervisor = self.host.supervisor
        if not supervisor._start_allowed(request):
            raise PermissionError("Terminal session lacks current authorization")
        verdict = supervisor.quota.reserve(request, user_initiated=user_initiated)
        if verdict.verdict != "allow":
            from attention.runtime.quota import ReservationDenied
            raise ReservationDenied(verdict)
        context = RunContext(goal_id=request.goal_id, run_id=request.run_id,
                             actor_id="main" if request.role == "main" else request.worker_id,
                             role=request.role, grant_id=request.grant_id, fence=request.fence)
        launch, arriving = {}, ()
        if getattr(request, "tool", "claude") == "codex" and first_message:
            arriving = getattr(first_message, "ids", ())
            line, note = first_message if isinstance(first_message, tuple) else (first_message, "")
            launch, first_message = {"prompt": line, "instructions": note}, None
        try:
            terminal = self._spawn(key, title, request, context, **launch)
        except Exception:
            supervisor._set_state(request.run_id, "failed")
            supervisor.quota.release(request.run_id)
            raise
        events_of(self.host).record("terminal_open", key=key, tool=getattr(request, "tool", "claude"),
                                    role=request.role, pid=terminal.process.pid, user=bool(user_initiated))
        if launch:
            terminal.prompted, terminal.idle = True, False  # it starts working on the prompt right away
            terminal.first_words = launch["prompt"]
            self._turn_by(terminal, user=False)   # handed over by the Host, as when it is typed in (inject)
            terminal.arriving = arriving
            if not terminal.codex_hooks:   # nothing will say the turn began
                self._arrived(terminal)
        if first_message:
            terminal.queue.append(first_message)
        terminal.user_engaged = user_initiated and request.role == "worker"
        self.terminals[key] = terminal
        return terminal

    def claude_dir(self) -> Path:
        if self.user_claude_dir is not None:
            return Path(self.user_claude_dir)
        user = getattr(self.host.adapter, "user_claude", None)
        return user.config_dir() if user is not None else Path.home() / ".claude"

    def _turn_by(self, terminal, user):
        """Who started a worker's turn: the user (talking to it themself) or the Host (work handed over)."""
        if getattr(terminal, "role", None) != "worker":
            return
        if user and getattr(self.host, "initiatives", None) is not None:
            self.host.initiatives.user_typed(terminal.key)   # talking to the secretary's own research = taking it over
        if hasattr(self.host, "turn_started"):
            self.host.turn_started(terminal.key, by_user=user)

    def engage(self, terminal):
        if terminal.role == "worker" and not terminal.user_engaged:
            terminal.user_engaged = True
            self.host.supervisor.quota.mark_user_held(terminal.run_id)

    def open_user_session(self, key, title, session_id, workspace, reporting=None) -> Terminal:
        """Reopen a session the user started elsewhere, with the user's own Claude config and permissions.
        The Host adds a Stop hook so it can tell when the session is idle and, given `reporting` (an MCP config),
        Attention's reporting tool so the session can tell the secretary about milestones."""
        from attention.lifecycle import stopped
        if stopped(self.host) or getattr(self.host.supervisor,"user_stopping",False):
            raise PermissionError("Background work was explicitly stopped")
        existing = self.get(key)
        if existing:
            return existing
        profile = self.host.adapter.profile
        directory = self.host.artifacts.paths.root_dir / "runtime" / "terminals"
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        hook_file = directory / f"stop-{key}.jsonl"
        hook_file.write_text("")
        hook_file.chmod(0o600)
        hook = _hook_config(hook_file)
        settings_path = directory / f"settings-{key}.json"
        _private_json(settings_path, {"hooks": {"Stop": hook, "StopFailure": hook, "UserPromptSubmit": hook, "Notification": hook}})
        user = getattr(self.host.adapter, "user_claude", None)
        cli = self.host.adapter.cli() if hasattr(self.host.adapter, "cli") else profile.cli_path
        argv = [str(cli), "--resume", session_id, "--settings", str(settings_path)]
        if reporting is not None:
            argv += ["--mcp-config", str(reporting), "--append-system-prompt", "\n\n".join(
                part for part in (LINKED_SESSION_NOTE, self._linked_memory(key)) if part)]
        # Exactly the user's own Claude: their environment and default config directory (where its login lives).
        env = user.environment() if user is not None else {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "TMPDIR", "HOME") if k in os.environ}
        if self.user_claude_dir is not None:
            env["CLAUDE_CONFIG_DIR"] = str(self.user_claude_dir)
        env.update({"TERM": "xterm-256color", "COLORTERM": "truecolor", **NO_SELF_UPDATE})
        process, master = self._pty_process(argv, workspace, env)
        terminal = Terminal(key, title, None, process, master, hook_file, str(self.claude_dir()))
        terminal.session_id, terminal.user_engaged, terminal.prompted = session_id, True, True
        terminal.idle = True
        self.terminals[key] = terminal
        return terminal

    def _linked_memory(self, key) -> str:
        memory = getattr(self.host, "memory", None)
        return memory.for_task(key, writable=False) if memory is not None else ""

    def _pty_process(self, argv, cwd, env):
        master, slave = os.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 32, 110, 0, 0))

        def controlling_tty():
            os.setsid()
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        process = subprocess.Popen(argv, cwd=cwd, env=env, stdin=slave, stdout=slave, stderr=slave,
                                   preexec_fn=controlling_tty, close_fds=True)
        os.close(slave)
        os.set_blocking(master, False)
        return process, master

    def _spawn(self, key, title, request, context, prompt="", instructions=""):
        store, clock = self.host.store, self.host.clock
        with store.transaction() as connection:
            connection.execute("UPDATE runs SET state='running',started_at=? WHERE run_id=?",
                               (clock.now().isoformat(), request.run_id))
        spec = self.host.adapter.build_launch(request, context)
        argv, skip = [], False
        for part in spec.argv:
            if skip:
                skip = False
            elif part in PRINT_ONLY_OPTIONS:
                skip = True
            elif part not in PRINT_ONLY_FLAGS:
                argv.append(part)
        settings_path = Path(argv[argv.index("--settings") + 1])
        home = settings_path.parent  # Attention's own per-agent files; the Claude config stays the user's
        hook_file = home / f"stop-{request.run_id}.jsonl"
        hook_file.write_text("")
        hook_file.chmod(0o600)
        if getattr(request, "tool", "claude") == "codex":
            return self._spawn_codex(key, title, request, argv, spec, home, hook_file, prompt, instructions)
        settings = json.loads(settings_path.read_text())
        hook = _hook_config(hook_file)
        settings["hooks"] = {"Stop": hook, "StopFailure": hook, "UserPromptSubmit": hook, "Notification": hook}
        memory = getattr(self.host, "memory", None)
        reread = memory.reread_command(request.goal_id) if memory is not None else None
        if reread:   # its instructions carry the files as they were at the start; after compacting it needs them as they are
            settings["hooks"]["SessionStart"] = [{"matcher": "compact", "hooks": [
                {"type": "command", "command": reread, "timeout": HOOK_TIMEOUT}]}]
        settings["skipDangerousModePermissionPrompt"] = True  # the bypass-mode confirmation defaults to "No, exit"
        _private_json(settings_path, settings)
        # Folder trust is the user's call: if Claude asks, the question shows in this tab and the Host waits.
        master, slave = os.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 32, 110, 0, 0))
        env = {**spec.env, "TERM": "xterm-256color", "COLORTERM": "truecolor", **NO_SELF_UPDATE}

        def controlling_tty():
            os.setsid()
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        process = subprocess.Popen(argv, cwd=spec.cwd, env=env, stdin=slave, stdout=slave, stderr=slave,
                                   preexec_fn=controlling_tty, close_fds=True)
        os.close(slave)
        os.set_blocking(master, False)
        self.host.supervisor.process_registry.register(request.run_id, "cli", process.pid)
        terminal = Terminal(key, title, request, process, master, hook_file, str(home))
        self._refresh_lease(terminal, insert=True)
        return terminal

    def _spawn_codex(self, key, title, request, claude_argv, spec, home, hook_file, prompt, instructions):
        """The same task session on Codex: its own command line, the reporting tools and the run's folder from the
        launch Attention prepared for Claude (that build also checks the run's authority)."""
        from attention.agents import codex
        user = getattr(self.host.adapter, "user_claude", None)
        env = user.environment() if user is not None else dict(os.environ)
        cli = codex.find(env)
        if cli is None:
            raise ValueError("Codex isn't installed: no `codex` command in the user's Terminal")
        session = request.session_id if request.session_id and codex.session_file(env, request.session_id) else None
        mcp = Path(claude_argv[claude_argv.index("--mcp-config") + 1])
        hooks, note, skills_off = None, None, []
        from attention.secretary_kit import codex_shared_skills
        kit = getattr(self.host, "kit", None)
        if request.role == "main" and kit is not None:
            skills_off = kit.codex_launch(spec.cwd)   # the Skills the user ticked for the secretary
        elif Path(spec.cwd) == self.host.artifacts.paths.workspace_root():
            skills_off = codex_shared_skills(spec.cwd)  # the secretary's own Skills sit in this shared folder
        if request.role == "main":
            # The secretary: its rules and its memory as instructions, and Attention's trusted hooks so Host
            # messages show one line on screen with the details as hidden context (as on Claude).
            prompt_file = claude_argv[claude_argv.index("--system-prompt-file") + 1] if "--system-prompt-file" in claude_argv else None
            note = Path(prompt_file).read_text(encoding="utf-8") if prompt_file else ""
            if getattr(request, "hooks", True):
                hooks = codex.hook_wrapper(self.host.artifacts.paths.root_dir)
        elif getattr(self.host, "memory", None) is not None:
            instructions = "\n\n".join(part for part in (instructions, self.host.memory.for_task(request.goal_id)) if part)
        argv = codex.argv(cli, spec.cwd, mcp, hook_file, session_id=session, instructions=instructions,
                          prompt=prompt, project=bool(getattr(request, "project", False)), hooks=hooks, note=note,
                          skills_off=skills_off)
        env = {**env, "ATTENTION_HOOK_FILE": str(hook_file)}
        master, slave = os.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 32, 110, 0, 0))

        def controlling_tty():
            os.setsid()
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        process = subprocess.Popen(argv, cwd=spec.cwd, env={**env, "TERM": "xterm-256color", "COLORTERM": "truecolor"},
                                   stdin=slave, stdout=slave, stderr=slave, preexec_fn=controlling_tty, close_fds=True)
        os.close(slave)
        os.set_blocking(master, False)
        self.host.supervisor.process_registry.register(request.run_id, "cli", process.pid)
        terminal = Terminal(key, title, request, process, master, hook_file, str(home))
        terminal.session_id = session
        terminal.codex_hooks = hooks is not None
        terminal.codex_env, terminal.cwd = env, Path(spec.cwd)
        self._refresh_lease(terminal, insert=True)
        return terminal

    def _refresh_lease(self, terminal, insert=False):
        from attention.runtime.supervisor import process_identity
        if terminal.request is None:
            return  # the user's own session is not a Host-managed run
        clock = self.host.clock
        until = (clock.now() + timedelta(seconds=self.host.supervisor.quota.settings.run_timeout_seconds)).isoformat()
        with self.host.store.transaction() as connection:
            connection.execute("UPDATE runs SET lease_until=? WHERE run_id=?", (until, terminal.run_id))
            if insert:
                connection.execute(
                    "INSERT INTO session_leases(session_key,owner,expires_at,pid,process_identity) VALUES (?,?,?,?,?) "
                    "ON CONFLICT(session_key) DO UPDATE SET owner=excluded.owner,expires_at=excluded.expires_at,"
                    "pid=excluded.pid,process_identity=excluded.process_identity",
                    ("terminal:" + terminal.key, terminal.run_id, until, terminal.process.pid,
                     process_identity(terminal.process.pid)),
                )
            else:
                connection.execute("UPDATE session_leases SET expires_at=? WHERE owner=?", (until, terminal.run_id))

    # ---- running ----------------------------------------------------------------------------------
    def poll(self):
        for terminal in list(self.terminals.values()):
            if terminal.process is None:
                continue
            self._drain(terminal)
            self._read_hooks(terminal)
            if self._codex_turn_failed(terminal) or self._turn_ended_without_hook(terminal):
                self._read_hooks(terminal)
            self._compact_hook_log(terminal)
            if terminal.process.poll() is not None:
                self._finish(terminal)
            elif terminal.closing_since is not None:
                self._hurry(terminal)
            if (terminal.user_draft_pending and not getattr(terminal, "draft", "").strip()
                    and time.time() - getattr(terminal, "submitted_at", 0.0) > SUBMIT_GRACE):
                terminal.user_draft_pending = False   # an Enter that started no turn (a /command, a menu choice)
            else:
                self._refresh_lease(terminal)
                self._retry_submit(terminal)
                self._maybe_close(terminal)

    def _codex_record(self, terminal):
        """This Codex session's own record, once it can be told which one it is."""
        if getattr(terminal, "codex_env", None) is None:
            return None
        from attention.agents import codex
        current = terminal.codex_record
        if current is not None and terminal.session_id in (None, codex.session_id_of(current)):
            return current
        if time.time() - terminal.codex_looked_at < 1.0:
            return None
        terminal.codex_looked_at = time.time()
        if terminal.session_id:
            found = codex.session_file(terminal.codex_env, terminal.session_id)
        elif not terminal.first_words or terminal.awaiting_trust or terminal.awaiting_login:
            return None   # nothing has reached it yet, so any session in this folder is somebody else's
        else:
            taken = {t.session_id for t in self.terminals.values() if t is not terminal and t.session_id}
            found = codex.new_session(terminal.codex_env, terminal.cwd, terminal.opened_at - 1.0, taken,
                                      words=terminal.first_words)
        if found is not None:
            terminal.codex_record, terminal.codex_offset = found, 0
            if not terminal.session_id:
                terminal.session_id = codex.session_id_of(found)
                self._record_session(terminal)
        return found

    def _codex_turn_failed(self, terminal) -> bool:
        """Codex tells nobody when a turn fails; its record does. Passed on as the report Claude would have sent."""
        if getattr(terminal, "tool", "claude") != "codex" or getattr(terminal, "codex_env", None) is None:
            return False
        if terminal.idle:
            terminal.screen_error = None
            return False
        from attention.agents import codex
        record = self._codex_record(terminal)
        if record is not None:
            failed, terminal.codex_offset = codex.failed_turns(record, terminal.codex_offset)
            # Not history, a turn already counted from the screen, or one that was over before the latest message.
            since = max(terminal.opened_at, terminal.failed_at, terminal.sent_at)
            for turn in failed[-1:]:
                if turn["at"] > since:
                    terminal.screen_error = None
                    return self._append_report(terminal, "StopFailure", turn_id=turn["turn_id"],
                                               error=LOGIN_ERROR if turn["signed_out"] else turn["message"])
        if terminal.screen_error and time.time() - terminal.screen_error[1] > CODEX_RECORD_GRACE:
            text, terminal.screen_error = terminal.screen_error[0], None
            if record is None or not codex.turn_open(record):   # still on it: an old line, drawn again
                self._turn_failed(terminal, text)
        return False

    def _turn_ended_without_hook(self, terminal) -> bool:
        """A turn whose Stop hook never reported (it once hung for over ten minutes) would look busy for ever. Claude's
        own record says when a turn is over: its last message is a final answer and nothing came after. After a quiet
        while, end the turn as if the hook had reported it; a late report of the same turn is then ignored. Codex's record
        says it too; while that can't be found, a screen that stopped changing does the same job (see below)."""
        now = time.time()
        if getattr(terminal, "awaiting_trust", False) or _menu_open(terminal):
            return False   # quiet because it waits for the user on a menu: nothing has been answered
        if (getattr(terminal, "tool", "claude") == "codex" and not terminal.idle and terminal.prompted
                and now - terminal.last_hook_at >= TURN_END_GRACE and now - terminal.last_activity >= TURN_END_GRACE):
            # Codex's screen counts the seconds while it works; a screen quiet this long is sitting at its prompt.
            if now - terminal.fallback_checked_at < 30:
                return False
            terminal.fallback_checked_at = now
            record = self._codex_record(terminal)
            if record is not None:
                from attention.agents.codex import turn_open
                if turn_open(record):
                    return False
            return self._append_stop(terminal)
        if (terminal.idle or not terminal.prompted or getattr(terminal, "tool", "claude") != "claude" or not terminal.session_id
                or now - terminal.last_hook_at < TURN_END_GRACE or now - terminal.fallback_checked_at < 30):
            return False
        terminal.fallback_checked_at = now
        if terminal.transcript is None:
            terminal.transcript = self._find_transcript(terminal)
        if terminal.transcript is None or not _final_answer_before(terminal.transcript, now - TURN_END_GRACE):
            return False
        return self._append_stop(terminal)

    def _append_stop(self, terminal) -> bool:
        """End the turn as if its tool had reported it; a late report of the same turn is then ignored."""
        if not self._append_report(terminal, "Stop"):
            return False
        terminal.skip_late_stop = True
        return True

    @staticmethod
    def _append_report(terminal, kind, **more) -> bool:
        line = json.dumps({"hook_event_name": kind, "session_id": terminal.session_id, "attention_fallback": True, **more})
        try:
            fd = os.open(terminal.hook_file, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW)
            try:
                os.write(fd, (line + "\n").encode())
            finally:
                os.close(fd)
        except OSError:
            return False
        return True

    def _find_transcript(self, terminal):
        roots = [Path(terminal.config_dir) / "projects", Path(terminal.config_dir) / ".claude" / "projects",
                 self.claude_dir() / "projects"] if terminal.config_dir else [self.claude_dir() / "projects"]
        for root in roots:
            for path in root.glob(f"*/{terminal.session_id}.jsonl"):
                return path
        return None

    def request_close(self, key):
        terminal = self.get(key)
        if terminal is not None:
            terminal.pending_close = True

    def _maybe_close(self, terminal):
        if terminal.key == SECRETARY:
            return
        now = time.time()
        quiet = (terminal.idle or not terminal.prompted) and not terminal.awaiting_submit and not terminal.queue and not getattr(terminal,"user_draft_pending",False)
        user_away = now - terminal.last_user_input > self.close_grace
        idle_too_long = now - terminal.last_activity > self.idle_reclaim
        # A secretary-run executor closes when the secretary says so; one the user talked to only after long inactivity.
        wanted = idle_too_long if terminal.user_engaged else (terminal.pending_close or idle_too_long)
        if quiet and user_away and wanted:
            self.stop(terminal.key)

    def _retry_submit(self, terminal):
        """An Enter can be lost while the interface is still starting or digesting a long paste."""
        if not terminal.awaiting_submit or time.time() < terminal.submit_deadline:
            return
        if terminal.last_user_input > terminal.submit_deadline - self.submit_timeout or terminal.submit_retries >= self.submit_retries:
            terminal.awaiting_submit = False  # the user took over this input, or it keeps failing: stop pressing
            return
        terminal.submit_retries += 1
        terminal.submit_deadline = time.time() + self.submit_timeout
        self._press_enter(terminal)

    def _press_enter(self, terminal):
        os.write(terminal.master, b"\r")

    def _screen_tail(self, terminal, size=3000) -> str:
        text = bytes(terminal.buffer[-size:]).decode("utf-8", "replace")
        return " ".join(re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(\x07|\x1b\\)|\x1b.", " ", text).split())[-800:]

    def _observe(self, terminal, chunk: bytes):
        if getattr(terminal, "tool", "claude") == "codex":
            # Codex has no "turn failed" hook: its errors appear as a ■ line, e.g. "■ unexpected status 401 …". The line
            # can be split between two reads (even inside ■'s bytes), so the end of the previous read is searched too.
            # Nothing is kept once an error was found or between turns, so one error line is reported once.
            recent = bytes(getattr(terminal, "error_tail", b"")) + chunk
            error = CODEX_ERROR.search(recent.decode("utf-8", "replace")) if not terminal.idle else None
            terminal.error_tail = b"" if error or terminal.idle else recent[-600:]   # idle output never counts
            if error and getattr(terminal, "codex_env", None) is None:
                self._turn_failed(terminal, error.group(0))
            elif error:   # its own record is about to say the same, with the reason (it may not be found yet)
                terminal.screen_error = (error.group(0), time.time())
        if getattr(terminal, "tool", "claude") == "codex":
            from attention.agents.codex import TERMINAL_QUERIES
            for query, answer in TERMINAL_QUERIES:
                for _ in range(chunk.count(query)):
                    try:
                        os.write(terminal.master, answer)
                    except OSError:
                        pass
        terminal.buffer.extend(chunk)
        terminal.last_activity = time.time()
        text = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\x1b[()][A-Z0-9]|\s", "", chunk.decode("utf-8", "replace"))
        terminal._tail = (terminal._tail + text)[-400:]
        if hasattr(terminal, "answered") and self._observe_login(terminal):
            pass
        elif TRUST_QUESTION.search(terminal._tail):
            if getattr(terminal, "awaiting_login", False):
                self._signed_in(terminal)
            terminal.awaiting_trust, terminal._tail = True, ""
        elif not terminal.idle and INTERRUPTED.search(terminal._tail):
            # Esc stops a turn without a Stop hook: without this the session would look busy forever.
            terminal.idle, terminal._tail = True, ""

    def _observe_login(self, terminal) -> bool:
        """Follow the sign-in menu and the signed-out footer on screen. True when the screen's end was used up."""
        tail = terminal._tail
        menu = None
        if not terminal.answered or terminal.login_asked or (time.time() - terminal.last_user_input < MENU_AFTER_COMMAND
                                     and getattr(terminal, "sent_draft", "").startswith(("/", "\x00"))):
            menu = next(reversed(list(LOGIN_MENU.finditer(tail))), None)
        if menu and not LOGIN_CLOSED.search(tail, menu.end()) and not UNDER_INPUT.search(tail, menu.end()):
            terminal.login_asked = False
            terminal.awaiting_login, terminal.login_retry_at, terminal._tail = True, float("inf"), ""
            terminal.user_draft_pending = False   # the /login that opened it went through
            return True
        if terminal.awaiting_login:
            menu_open = _menu_open(terminal)
            if LOGIN_DONE.search(tail) or (menu_open and AT_INPUT.search(tail) and not SIGNED_OUT_FOOTER.search(tail)):
                self._signed_in(terminal)
                terminal._tail = ""
                return True
            if menu_open and LOGIN_CLOSED.search(tail):   # cancelled: back to how it was
                self._login_menu_closed(terminal)
                terminal._tail = ""
                return True
        elif not terminal.answered and SIGNED_OUT_FOOTER.search(tail):
            self._signed_out(terminal)
        return False

    @staticmethod
    def _signed_out(terminal):
        """Leave it to the user for a while; then one waiting message is tried, since they may have signed in elsewhere."""
        menu_open = _menu_open(terminal)
        terminal.awaiting_login = terminal.login_failed = True
        if not menu_open:   # (with the menu open, nothing is typed until it is closed)
            terminal.login_retry_at = time.time() + LOGIN_RETRY

    @staticmethod
    def _signed_in(terminal):
        terminal.awaiting_login = terminal.login_failed = terminal.login_asked = False
        terminal.signed_in_here = True
        terminal.retry_after = 0.0   # what it waited for is settled

    def _login_menu_closed(self, terminal):
        terminal.awaiting_login = False
        if terminal.login_failed:
            self._signed_out(terminal)

    def _drain(self, terminal):
        while True:
            try:
                chunk = os.read(terminal.master, 65536)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                return
            if not chunk:
                return
            self._observe(terminal, chunk)
            overflow = len(terminal.buffer) - BUFFER_LIMIT
            if overflow > 0:
                del terminal.buffer[:overflow]
                terminal.base += overflow

    def _compact_hook_log(self, terminal):
        """Discard only fully consumed temporary hook bytes with no pending delivery.

        Hold the same kernel lock as the hook writer. Never delete a receipt required
        for recovery, a partial record, a model transcript, or an artifact.
        """
        if terminal.inflight or terminal.delivery_id or terminal.awaiting_submit:
            return
        path=Path(terminal.hook_file)
        try:
            if path.stat().st_size<=2*1024*1024 or path.with_suffix(".pending.json").exists():return
            with self.host.store.transaction() as connection:
                for row in connection.execute("SELECT value_json FROM settings WHERE key LIKE 'terminal_delivery:%'"):
                    if json.loads(row[0]).get("hook_file")==str(path):return
            import stat
            lock=os.open(path.with_suffix(".lock"),os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
            try:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                if path.with_suffix(".pending.json").exists():return
                log=os.open(path,os.O_RDWR|os.O_NOFOLLOW)
                try:
                    info=os.fstat(log)
                    if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode & 0o077 or info.st_size!=terminal.hook_offset:return
                    os.ftruncate(log,0);terminal.hook_offset=0
                finally:os.close(log)
            finally:os.close(lock)
        except (OSError,ValueError,TypeError):
            return

    def _read_hooks(self, terminal):
        try:
            with open(terminal.hook_file, "rb") as stream:
                stream.seek(terminal.hook_offset)
                data = stream.read(2*1024*1024)
        except OSError:
            return
        complete = data.rfind(b"\n")
        if complete < 0:
            return
        terminal.hook_offset += complete + 1
        for line in data[:complete].splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except ValueError:
                continue
            if not isinstance(payload, dict):
                continue
            if getattr(terminal, "tool", "claude") == "codex":
                from attention.agents.codex import turn_ended
                payload = turn_ended(payload) or payload
            terminal.last_hook_at = time.time()
            if (payload.get("hook_event_name") in ("Stop", "StopFailure") and terminal.skip_late_stop
                    and not payload.get("attention_fallback")):
                terminal.skip_late_stop = False   # the late report of a turn already ended from Claude's record
                continue
            if payload.get("hook_event_name") == "Notification":
                if payload.get("notification_type") == "auth_success" and getattr(terminal, "awaiting_login", False):
                    self._signed_in(terminal)
                # Only a stop that needs the user's answer. idle_prompt comes a minute after a turn ended (Claude
                # waiting for the next message), and other kinds (auth_success…) need nothing.
                if (payload.get("notification_type") in WAITING_KINDS and not terminal.idle
                        and (terminal.session_id is None or payload.get("session_id") == terminal.session_id)):
                    terminal.waiting_on_user = True
                    events_of(self.host).record("terminal_waiting", key=terminal.key, kind=payload.get("notification_type"))
                continue
            if payload.get("hook_event_name") == "UserPromptSubmit":
                terminal.waiting_on_user = False
                terminal.skip_late_stop = terminal.login_asked = False
                if _menu_open(terminal):
                    self._login_menu_closed(terminal)   # a message went in, so no menu is open
                # A turn really started, unless its failure (Codex's ■ line, read from the screen) came in first.
                terminal.idle = terminal.ended_early
                terminal.ended_early = False
                exact = " ".join(str(payload.get("prompt", "")).split()) in terminal.injected
                receipt = (terminal.host_delivery_id is not None
                           and payload.get("attention_delivery_id") == terminal.host_delivery_id)
                host_typed = exact or receipt
                # A notice says nothing about what the user is typing: a draft stays a draft.
                notice = (not host_typed and bool(_NOTICE.search(str(payload.get("prompt", ""))))
                          and not _own_words(payload.get("prompt")))
                if not host_typed and not notice:   # the user's own message: no draft, and no Enter left to wait for
                    terminal.user_draft_pending, terminal.submitted_at = False, 0.0
                if isinstance(payload.get("session_id"), str):
                    terminal.session_id = payload["session_id"]
                    self._record_session(terminal)
                if host_typed:
                    self.deliveries.phase(terminal.delivery_id, "submitted")
                    terminal.awaiting_submit = False
                    terminal.host_delivery_id = None
                if not notice:   # a message of the user's own carries along whatever was still in the input box
                    self._arrived(terminal)
                self._record_prompt(terminal, payload.get("prompt"), host_typed)
                terminal.turn_started = time.time()
                events_of(self.host).record("turn_start", key=terminal.key,
                                            by="host" if host_typed else "notice" if notice else "user")
                continue
            # StopFailure: the turn ended on an API error (e.g. the gateway was unreachable). It is over all the same;
            # without it the session would look busy forever. What it was given is not replayed (it may have acted).
            failed = payload.get("hook_event_name") == "StopFailure"
            if payload.get("hook_event_name") != "Stop" and not failed:
                continue
            if terminal.session_id is None and not payload.get("attention_fallback") and self._side_session(terminal, payload.get("session_id")):
                continue
            if terminal.session_id is not None and payload.get("session_id") != terminal.session_id:
                continue
            if payload.get("turn_id"):
                if payload["turn_id"] == terminal.last_turn:
                    continue
                terminal.last_turn = payload["turn_id"]
            terminal.idle = True
            terminal.waiting_on_user = False
            started = getattr(terminal, "turn_started", None)
            events_of(self.host).record("turn_end", key=terminal.key, failed=failed,
                                        secs=round(time.time() - started, 1) if started else None)
            terminal.turn_started = None
            terminal.turns += 1
            terminal.last_activity = time.time()
            if failed:
                self._turn_failed(terminal, str(payload.get("error") or payload.get("message") or ""))
            elif terminal.inflight:
                if terminal.delivery_id:
                    if not self.deliveries.complete(terminal.delivery_id):
                        self.deliveries.recover({t.run_id for t in self.terminals.values() if t.alive() and t is not terminal})
                    terminal.delivery_id = None
                else:  # a claim without a delivery record; recovery never blindly retries it
                    self.host.store.finish_events(terminal.inflight, "terminal")
                terminal.inflight = []
            if isinstance(payload.get("session_id"), str):
                terminal.session_id = payload["session_id"]
                self._record_session(terminal)
            if not failed:
                self._answers_settled(terminal, failed=False)
                terminal.failures, terminal.retry_after = 0, 0.0
                if not payload.get("attention_fallback"):   # its own word that it answered, so it is signed in
                    terminal.answered = True
                    if getattr(terminal, "awaiting_login", False):
                        self._signed_in(terminal)
                if self.on_turn_end:
                    self.on_turn_end(terminal, payload)

    def _answers_settled(self, terminal, failed):
        """The turn that carried answers to question cards is over. Those cards are closed, so if it failed the answers
        go back in the queue: otherwise nothing would ever bring them up again."""
        answers, terminal.answers = getattr(terminal, "answers", []), []
        if failed and answers:
            with self.host.store.transaction() as connection:
                for ident in answers:
                    connection.execute("UPDATE inbox_events SET state='pending',claimed_by=NULL,processed_at=NULL WHERE event_id=?", (ident,))

    def _side_session(self, terminal, session_id) -> bool:
        """Codex names a new task in a side session of its own, whose end is reported first. It keeps no record."""
        if getattr(terminal, "codex_env", None) is None or self._codex_record(terminal) is not None:
            return False   # (with the record found, the ID is known and the check that follows decides)
        from attention.agents import codex
        return (codex.sessions_dir(terminal.codex_env).is_dir()
                and codex.session_file(terminal.codex_env, str(session_id or "")) is None)

    def _turn_failed(self, terminal, error):
        """A turn ended on a model-service error (Claude's StopFailure, Codex's ■ line): it didn't handle what it was
        given. Host messages aren't crossed off: the secretary is asked about them again later (routine checks are
        dropped). Each failure in a row waits longer before Host messages are typed in again."""
        terminal.idle = True
        terminal.ended_early = True   # its start may still be unread in the hook log
        terminal.failures += 1
        terminal.failed_at = time.time()
        self._answers_settled(terminal, failed=True)
        if error == LOGIN_ERROR or CODEX_SIGNED_OUT.search(error):
            self._signed_out(terminal)
        pause = min(FAILURE_PAUSE_CAP, self.failure_pause * 2 ** (terminal.failures - 1))
        terminal.retry_after = time.time() + pause
        if terminal.inflight:
            if terminal.delivery_id:
                self.deliveries.unfinished(terminal.delivery_id)
            else:  # a claim without a delivery record: back to the queue
                with self.host.store.transaction() as connection:
                    for ident in terminal.inflight:
                        connection.execute("UPDATE inbox_events SET state='pending',claimed_by=NULL "
                                           "WHERE event_id=? AND claimed_by='terminal' AND state='claimed'", (ident,))
            terminal.delivery_id, terminal.inflight = None, []
        events_of(self.host).record("turn_failed", key=terminal.key, failures=terminal.failures, pause=round(pause))
        if self.on_turn_failure:
            self.on_turn_failure(terminal, error)

    def _record_session(self, terminal):
        with self.host.store.transaction() as connection:
            connection.execute("UPDATE runs SET session_id=? WHERE run_id=?", (terminal.session_id, terminal.run_id))
            if terminal.key == SECRETARY:
                connection.execute("UPDATE secretary_sessions SET session_id=?,updated_at=? WHERE secretary_id='personal'",
                                   (terminal.session_id, self.host.clock.now().isoformat()))

    def _finish(self, terminal):
        self._drain(terminal)
        self._read_hooks(terminal)
        terminal.exit_code = terminal.process.returncode if terminal.process.returncode is not None else -signal.SIGKILL
        events_of(self.host).record("terminal_exit", key=terminal.key, code=terminal.exit_code,
                                    closing_secs=round(time.monotonic() - terminal.closing_since, 2)
                                    if terminal.closing_since is not None else None)
        terminal.process = None
        self._answers_settled(terminal, failed=not terminal.idle)   # closed in the middle of the turn that had them
        if terminal.inflight:
            if terminal.delivery_id:
                self.deliveries.recover({t.run_id for t in self.terminals.values() if t.alive()})
                terminal.delivery_id = None
            else:  # a claim without a delivery record
                with self.host.store.transaction() as connection:
                    for ident in terminal.inflight:
                        connection.execute("UPDATE inbox_events SET state='pending',claimed_by=NULL "
                                           "WHERE event_id=? AND claimed_by='terminal' AND state='claimed'", (ident,))
            terminal.inflight = []
        try:
            os.close(terminal.master)
        except OSError:
            pass
        if terminal.request is None:
            return
        supervisor = self.host.supervisor
        supervisor._set_state(terminal.run_id, "succeeded" if terminal.exit_code in (0, -signal.SIGTERM, -signal.SIGINT) else "failed")
        supervisor.quota.release(terminal.run_id)
        with self.host.store.transaction() as connection:
            connection.execute("DELETE FROM session_leases WHERE owner=?", (terminal.run_id,))
            for row in connection.execute("SELECT key,value_json FROM settings WHERE key=?",
                                          ("owned_process:cli:" + terminal.run_id,)).fetchall():
                value = json.loads(row[1])
                value["state"] = "terminated"
                connection.execute("UPDATE settings SET value_json=? WHERE key=?", (encode(value), row[0]))

    # ---- user and Host input ----------------------------------------------------------------------
    def read(self, key, after=0):
        self.poll()
        terminal = self.terminals.get(key)
        if terminal is None:
            raise KeyError(key)
        start = max(after, terminal.base)
        data = bytes(terminal.buffer[start - terminal.base:])
        return {"offset": terminal.base + len(terminal.buffer), "start": start, "data": data,
                "truncated": after < terminal.base, "open": terminal.alive()}

    async def wait_output(self, key, after, timeout):
        """Return once the terminal has output past `after`, has closed, or `timeout` passes.

        Wakes the moment the tool writes instead of checking on a timer: in a full-screen tool every wheel step
        is a redraw the window waits for, so a polling delay is felt on each one. The Host loop may read the output
        first; checking the buffer on each short wait covers that."""
        terminal = self.terminals.get(key)
        if terminal is None:
            return
        loop, deadline = asyncio.get_running_loop(), time.monotonic() + timeout
        while time.monotonic() < deadline:
            if terminal.base + len(terminal.buffer) > after or not terminal.alive():
                return
            readable = loop.create_future()
            try:
                loop.add_reader(terminal.master, lambda: readable.done() or readable.set_result(None))
            except (OSError, ValueError, RuntimeError):
                await asyncio.sleep(0.05)
                continue
            try:
                await asyncio.wait_for(readable, min(0.25, max(0.0, deadline - time.monotonic())))
            except asyncio.TimeoutError:
                pass
            finally:
                try:
                    loop.remove_reader(terminal.master)
                except (OSError, ValueError, RuntimeError):
                    pass
            self.poll()

    def write(self, actor, key, data: bytes):
        if actor.kind != "user":
            raise PermissionError("Only the user types into a terminal")
        terminal = self.get(key)
        if terminal is None:
            raise ValueError("Terminal is not open")
        # The window's terminal answers the tool's queries and reports focus by itself. That is not the user typing:
        # counted as typing, every reply held Host messages back for the typing grace and cancelled one being sent.
        reply_only = bool(_TERMINAL_REPLIES.fullmatch(data))
        if terminal.host_delivery_id is not None and not reply_only:
            from attention.agents.terminal_hook import discard_pending
            discard_pending(terminal.hook_file)
            terminal.host_delivery_id = None
            terminal.injected = []
            terminal.awaiting_submit = False  # do not retry Enter into a user's new draft
        if not reply_only:
            terminal.waiting_on_user = False   # the user is answering (a focus report or a scroll is not an answer)
            terminal.last_user_input = terminal.last_activity = time.time()
            _track_draft(terminal, data)
        sent, deadline = 0, time.monotonic() + 2.0
        try:
            while sent < len(data):
                try:
                    count = os.write(terminal.master, data[sent:])
                    if count <= 0:
                        raise OSError("Terminal write stalled")
                    sent += count
                except BlockingIOError:
                    import select
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not select.select([], [terminal.master], [], remaining)[1]:
                        raise OSError("Terminal write deadline")
        except OSError:
            raise ValueError("Terminal input delivery unknown; verify before entering it again") from None
        if reply_only:
            return
        if _menu_open(terminal):
            terminal.user_draft_pending = False
            return  # typing on the sign-in menu is not a message to the agent
        if terminal.awaiting_trust:
            if b"\r" in data:
                terminal.awaiting_trust = False  # answering the folder-trust question is not a message to the agent
                terminal.user_draft_pending=False
            return
        if getattr(terminal, "tool", "claude") == "codex" and not getattr(terminal, "codex_hooks", False):
            # No submit hook: real text typed before an Enter starts a turn; notify ends it.
            entered = _pressed_enter(data)
            body = _PASTE.sub(lambda m: m.group(1).replace(b"\r", b" "), data)
            before = body.split(b"\r")[0]
            visible = re.sub(rb"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(\x07|\x1b\\)|\x1b.|[\x00-\x1f\x7f]", b"", before)
            terminal.typed = (terminal.typed + visible.decode("utf-8", "replace"))[-200:]
            if entered:
                # A /command (/model, /status…) opens a menu or changes a setting; it is not a turn for the model.
                if terminal.typed.strip() and not terminal.typed.lstrip().startswith("/"):
                    terminal.idle = False
                    self._turn_by(terminal, user=True)
                    # Keep their words as the hook would (\x00 stands for text recalled with Up, which isn't visible).
                    words, terminal.sent_draft = getattr(terminal, "sent_draft", "").replace("\x00", ""), ""
                    terminal.first_words = getattr(terminal, "first_words", None) or words or None
                    self._record_prompt(terminal, words, host_typed=False)
                terminal.typed, terminal.user_draft_pending = "", False
        if _pressed_enter(data):
            terminal.ended_early = False
            terminal.sent_at = time.time()
            # Not "busy" yet: an Enter may submit nothing (empty line, a /command, a menu choice). Claude's
            # UserPromptSubmit hook marks the turn as started.
            terminal.prompted = True
            self.engage(terminal)

    def resize(self, actor, key, cols, rows):
        if actor.kind != "user":
            raise PermissionError("Only the user resizes a terminal")
        terminal = self.get(key)
        if terminal is None or not (10 <= cols <= 500 and 5 <= rows <= 200):
            raise ValueError("Invalid terminal or size")
        fcntl.ioctl(terminal.master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        if terminal.process:
            try:
                os.killpg(terminal.process.pid, signal.SIGWINCH)
            except OSError:
                pass

    def _answer_question(self, terminal, text):
        """The user sent this to the secretary: if it answers a question card, close the card."""
        if terminal.key != SECRETARY:
            return
        from attention.goals.decisions import answer_from_chat
        try:
            terminal.answers = getattr(terminal, "answers", []) + answer_from_chat(self.host.store, text)
        except (OSError, ValueError):
            pass

    def _record_prompt(self, terminal, prompt, host_typed):
        """Keep what the user typed themself as a user message, so it can later back an action that needs the
        user's word (marking work done). Anything the Host typed in is never recorded this way."""
        if not isinstance(prompt, str):
            return
        text = " ".join(prompt.split())
        if text in terminal.injected:
            terminal.injected.remove(text)
            return
        prompt = _own_words(prompt)
        if host_typed or not prompt:   # a notice goes on with whoever's turn it was
            return
        self._turn_by(terminal, user=True)
        self._answer_question(terminal, prompt)
        from attention.contracts import ActorContext, RuntimeEvent
        ident = str(uuid4())
        event = RuntimeEvent(event_id=ident, source="user", source_key="typed:" + ident, kind="user.typed",
                             payload={"text": prompt[:4000], "terminal": terminal.key}, created_at=self.host.clock.now())
        try:
            self.host.store.ingest(event, ActorContext(kind="user", actor_id="terminal:" + terminal.key))
            with self.host.store.transaction() as connection:  # the agent already has it; nothing to deliver
                connection.execute("UPDATE inbox_events SET state='processed',processed_at=? WHERE event_id=?",
                                   (self.host.clock.now().isoformat(), ident))
        except (OSError, ValueError):
            pass

    def can_inject(self, key):
        terminal = self.get(key)
        if terminal is None:
            return False
        reason = self._hold_reason(terminal)
        if reason != getattr(terminal, "hold_reason", None):   # logged when it changes, not on every check
            terminal.hold_reason = reason
            events_of(self.host).record("terminal_hold" if reason else "terminal_ready", key=key, reason=reason)
        return reason is None

    def _hold_reason(self, terminal):
        """Why the Host must not type into this terminal now, or None when it may."""
        now = time.time()
        if getattr(terminal,"user_draft_pending",False):
            return "draft"
        if now - terminal.opened_at < self.startup_grace:
            return "starting"
        if now - terminal.last_user_input < self.typing_grace:
            return "typing"
        if terminal.awaiting_trust:
            return "trust"  # never type into the trust question
        if getattr(terminal, "awaiting_login", False) and now < terminal.login_retry_at:
            return "login"
        if now < terminal.retry_after:
            return "retry"  # its last turn failed on a model-service error: give the service a moment
        if not terminal.prompted and (not terminal.buffer or now - terminal.last_activity < 1.0):
            return "settling"  # a fresh session: wait until its first screen has settled (a trust question may be on it)
        # A fresh session is waiting for its first prompt; afterwards only the Stop hook marks it idle.
        return None if terminal.idle or not terminal.prompted else "busy"

    async def inject(self, key, text, event_ids=(), note: str | None = None, new_work=True):
        """Type `text` in and submit it. With `note`, the screen shows only `text` (keep it one short line) and
        Claude receives `note` as hidden context when the prompt is submitted."""
        terminal = self.get(key)
        if terminal is None:
            raise ValueError("Terminal is not open")
        if getattr(terminal, "tool", "claude") == "codex" and not terminal.codex_hooks and note:
            text, note = text + "\n\n" + note, None
        if note:
            terminal.host_delivery_id = _pending_note(terminal, text, note)
        events_of(self.host).record("inject", key=key, events=len(event_ids), chars=len(text), note=bool(note))
        if new_work:   # the Host hands a worker new work: its result waits for the user again (asking how it goes doesn't)
            self._turn_by(terminal, user=False)
        terminal.prompted, terminal.sent_at = True, time.time()
        terminal.first_words = getattr(terminal, "first_words", None) or text
        terminal.inflight.extend(event_ids)
        self.deliveries.phase(terminal.delivery_id, "sending", terminal.host_delivery_id)
        terminal.injected = (terminal.injected + [" ".join(text.split())])[-20:]
        # Bracketed paste: long text is one paste, and the Enter that follows submits it instead of adding a newline.
        os.write(terminal.master, b"\x1b[200~" + " ".join(text.split()).encode("utf-8") + b"\x1b[201~")
        await asyncio.sleep(0.5)
        terminal.awaiting_submit, terminal.submit_retries = True, 0
        terminal.submit_deadline = time.time() + self.submit_timeout
        terminal.ended_early = False
        self._press_enter(terminal)
        terminal.idle = False
        if getattr(terminal, "tool", "claude") == "codex" and not terminal.codex_hooks:
            terminal.awaiting_submit = False
            self.deliveries.phase(terminal.delivery_id, "submitted")

    async def deliver_queued(self):
        """Type each terminal's next queued message (handoffs, follow-ups) once it is idle."""
        for terminal in list(self.terminals.values()):
            if terminal.queue and self.can_inject(terminal.key):
                message = terminal.queue.pop(0)
                terminal.arriving += getattr(message, "ids", ())
                if isinstance(message, tuple):
                    await self.inject(terminal.key, message[0], note=message[1])
                else:
                    await self.inject(terminal.key, message)
                if terminal.tool == "codex" and not terminal.codex_hooks:   # nothing will say the turn began
                    self._arrived(terminal)

    def _arrived(self, terminal):
        self.messages.arrived(terminal.arriving)
        terminal.arriving = ()

    # ---- closing ----------------------------------------------------------------------------------
    def close(self, actor, key):
        if actor.kind != "user":
            raise PermissionError("Only the user closes a terminal here")
        if key == SECRETARY:
            raise ValueError("The secretary stays resident; its terminal cannot be closed")
        if getattr(self.host, "initiatives", None) is not None:
            self.host.initiatives.user_closed(key)   # closing the secretary's own research before it delivered = declining it
        self.stop(key)

    def stop(self, key):
        """Ask a terminal's Claude to exit without waiting here: poll() finishes it once it is gone.

        Claude can take a few seconds to exit (its own exit hooks, flushing the transcript); waiting for that
        here would freeze the whole Host, including what the user types into other terminals.
        """
        self.messages.clear(key)   # closed on purpose, unlike quitting (close_now), which keeps them for next time
        terminal = self.terminals.get(key)
        if terminal is None or terminal.process is None or terminal.closing_since is not None:
            return
        terminal.closing_since = time.monotonic()
        terminal.queue.clear()
        try:
            os.killpg(terminal.process.pid, signal.SIGTERM)
        except OSError:
            pass
        if terminal.process.poll() is not None:
            self._finish(terminal)

    def _hurry(self, terminal):
        """A terminal asked to exit that is still running after the grace period is killed."""
        if time.monotonic() - terminal.closing_since < self.exit_grace:
            return
        try:
            os.killpg(terminal.process.pid, signal.SIGKILL)
        except OSError:
            pass

    def _settle_closing(self, key):
        """Reopening a terminal that is still exiting: let the old process finish first, never run two at once."""
        terminal = self.terminals.get(key)
        if terminal is not None and terminal.process is not None and terminal.closing_since is not None:
            self.close_now(key)

    def answered(self) -> set[str]:
        """The open terminals with nothing left to do: the last turn ended normally (or none was asked for) and no
        message is on its way in."""
        done = set()
        for terminal in list(self.terminals.values()):
            if not terminal.alive():
                continue
            self._read_hooks(terminal)   # a turn may have begun or ended since the last look
            if ((terminal.idle or not terminal.prompted) and not terminal.failures and not terminal.queue
                    and not terminal.inflight and not terminal.awaiting_submit):
                done.add(terminal.key)
        return done

    def close_now(self, key=None):
        closing = [t for t in self.terminals.values() if t.process is not None and key in (None, t.key)]
        for terminal in closing:   # ask them all first, so they exit side by side: a Mac shutting down doesn't wait long
            events_of(self.host).record("terminal_close", key=terminal.key)
            try:
                os.killpg(terminal.process.pid, signal.SIGTERM)
            except OSError:
                pass
        for terminal in closing:
            try:
                self._wait_reading(terminal, 3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(terminal.process.pid, signal.SIGKILL)
                except OSError:
                    pass
                try:
                    self._wait_reading(terminal, 10)
                except subprocess.TimeoutExpired:
                    import errno
                    try:os.getpgid(terminal.process.pid)
                    except OSError as error:
                        if error.errno!=errno.ESRCH:raise PermissionError("Terminal stop not confirmed") from None
                        # Another owned-process waiter can reap this direct child.
                        # ESRCH confirms absence; do not pretend a live process stopped.
                    else:raise PermissionError("Owned terminal process did not stop; retain ownership for retry") from None
            self._finish(terminal)

    def _wait_reading(self, terminal, timeout):
        """Wait for a terminal's process to exit while reading what it still writes.

        A session leader that exits with output nobody has read stays in the kernel's exit until that output is
        read; not even SIGKILL moves it on (macOS refuses the signal while it is exiting). Waiting without reading
        would take the full timeout every time."""
        deadline = time.monotonic() + timeout
        while terminal.process.poll() is None:
            left = deadline - time.monotonic()
            if left <= 0:
                raise subprocess.TimeoutExpired(terminal.process.args, timeout)
            self._drain(terminal)
            try:
                select.select([terminal.master], [], [], min(left, 0.05))
            except (OSError, ValueError):
                time.sleep(min(left, 0.05))

    def forget(self, key):
        self._settle_closing(key)
        terminal = self.terminals.get(key)
        if terminal and terminal.process is not None and terminal.process.poll() is not None:
            self._finish(terminal)  # exited but not yet wrapped up: release what it held before dropping it
        if terminal and terminal.process is None:
            del self.terminals[key]


WAITING_KINDS = ("permission_prompt", "elicitation_dialog")  # Claude's Notification kinds that wait for an answer
HOOK_TIMEOUT = 30  # seconds; Claude's default is ten minutes, and a turn isn't over for Attention until its hook ran


def _hook_config(hook_file: Path) -> list:
    return [{"hooks": [{"type": "command", "command": shlex.quote(str(_hook_script(hook_file))), "timeout": HOOK_TIMEOUT}]}]


CODEX_RECORD_GRACE = 5.0  # seconds an error line on Codex's screen waits for its record to give the reason
FAILURE_PAUSE_CAP = 600  # longest wait after failed turns in a row before Host messages are tried again
TURN_END_GRACE = 90  # seconds of quiet after a final answer before Claude's record is trusted over a missing hook


def _final_answer_before(transcript: Path, cutoff: float) -> bool:
    """Claude's record ends with a final answer (no tool call pending) written before `cutoff`."""
    try:
        with open(transcript, "rb") as stream:
            stream.seek(0, os.SEEK_END)
            stream.seek(max(0, stream.tell() - 512 * 1024))
            lines = stream.read().splitlines()
    except OSError:
        return False
    from datetime import datetime
    for raw in reversed(lines):
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("type") not in ("assistant", "user"):
            continue
        message = entry.get("message") if isinstance(entry.get("message"), dict) else {}
        if entry["type"] != "assistant" or message.get("stop_reason") not in ("end_turn", "stop_sequence"):
            return False
        try:
            return datetime.fromisoformat(str(entry.get("timestamp")).replace("Z", "+00:00")).timestamp() <= cutoff
        except ValueError:
            return False
    return False


def packaged_hook() -> Path | None:
    """The app's own tiny hook program (native/hook), next to the app's executable. Starting the whole backend for
    each hook took over a second, and once over ten minutes, leaving a finished turn looking busy."""
    import sys
    if not getattr(sys, "frozen", False):
        return None
    helper = Path(sys.executable).resolve().parents[2] / "MacOS" / "attention-hook"   # Contents/Resources/backend/…
    return helper if helper.is_file() and os.access(helper, os.X_OK) else None


def _hook_script(hook_file: Path) -> Path:
    """Run a bounded JSON parser shipped with Attention: the app's tiny hook program, else the same backend."""
    import sys
    script = hook_file.with_suffix(".sh")
    helper = packaged_hook()
    if helper is not None:
        argv = [str(helper), str(hook_file)]
    elif getattr(sys, "frozen", False):
        argv = [sys.executable, "terminal-hook", "--hook-file", str(hook_file)]
    else:
        argv = [sys.executable, "-I", str(Path(__file__).with_name("terminal_hook.py")), str(hook_file)]
    script.write_text("#!/bin/sh\nexec " + shlex.join(argv) + "\n", encoding="utf-8")
    script.chmod(0o700)
    return script


def _pending_note(terminal, line: str, note: str) -> str:
    import tempfile
    pending = Path(terminal.hook_file).with_suffix(".pending.json")
    delivery_id = str(uuid4())
    body = {"delivery_id": delivery_id, "session_id": getattr(terminal, "session_id", None),
            "prompt": " ".join(line.split()), "expires_at": time.time() + 60,
            "output": {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": note}}}
    fd, temporary = tempfile.mkstemp(prefix=pending.name + ".", dir=pending.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(body, stream, ensure_ascii=False)
        os.replace(temporary, pending)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return delivery_id


def screen_text(terminal) -> str:
    """A terminal's recent output as plain text (escape sequences removed), e.g. to explain why it ended."""
    raw = bytes(terminal.buffer[-8000:]).decode("utf-8", "replace")
    return re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\x1b[()][A-Z0-9]", "", raw)


def secretary_request(host, session_id):
    workspace = host.artifacts.paths.workspace_root()  # shared with project-less executors: trusted once
    workspace.mkdir(parents=True, exist_ok=True, mode=0o700)
    return RunRequest(run_id=str(uuid4()), goal_id="__office__", role="main", cwd=workspace, grant_id="__office__",
                      fence=1, input_event_ids=[], purpose="Interactive secretary terminal",
                      profile_id=getattr(getattr(host.adapter, "profile", None), "profile_id", "current"),
                      session_id=session_id)
