"""Switching the secretary's tool in Settings: only while it is idle, after a start check, then at once. A tool that
wants the user to sign in shows its own sign-in screen in the secretary's tab, and Attention waits for it."""
import json
from pathlib import Path
import sys
import time

import pytest

from attention.agents import codex
from attention.agents.terminals import SECRETARY
from test_secretary_terminal import USER, office, screen, tick, wait_for  # noqa: F401  (fixture)


def ready(host):
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    assert wait_for(lambda: not host.secretary_busy(), host)   # its first message delivered and answered
    return host.terminals.get(SECRETARY)


def test_focus_reports_and_arrow_keys_are_not_an_unsent_draft(office):
    host, _ = office
    terminal = ready(host)
    host.terminals.write(USER, SECRETARY, b"\x1b[I\x1b[O\x1b[C\x1b[D")      # clicking the terminal, moving the cursor
    assert not terminal.user_draft_pending
    host.terminals.write(USER, SECRETARY, b"abc")
    assert terminal.user_draft_pending
    host.terminals.write(USER, SECRETARY, b"\x7f\x7f\x7f")                   # typed, then deleted
    assert not terminal.user_draft_pending
    host.terminals.write(USER, SECRETARY, b"\x1b[A")                         # recalled from history: a draft
    assert terminal.user_draft_pending
    host.terminals.write(USER, SECRETARY, b"\x15")                           # Ctrl-U cleared it
    assert not terminal.user_draft_pending
    host.terminals.write(USER, SECRETARY, b"/model\r")                       # an Enter that starts no turn
    terminal.submitted_at -= 60
    host.terminals.poll()
    assert not terminal.user_draft_pending


def test_switching_waits_until_the_secretary_is_idle_then_happens_at_once(office, monkeypatch):
    from attention.goals.secretary import SecretaryBusy
    host, _ = office
    terminal = ready(host)
    monkeypatch.setattr(type(host), "tools_available", lambda self: {"claude": True, "codex": True})
    monkeypatch.setattr(type(host), "_codex_hooks_ready", lambda self: True)
    terminal.idle, terminal.prompted = False, True                             # mid-turn
    with pytest.raises(SecretaryBusy, match="空闲"):
        host.set_task_tool(USER, "codex")
    assert host.task_tool() == "claude"                                        # nothing saved
    terminal.idle = True
    host.set_task_tool(USER, "codex")
    assert host.task_tool() == "codex"
    assert wait_for(lambda: not terminal.alive(), host)                        # the secretary closed right away
    assert host.terminals.last_secretary_start == 0.0                          # and reopens on Codex next tick


def test_a_tool_that_does_not_start_is_not_switched_to(office, monkeypatch):
    host, _ = office
    ready(host)
    monkeypatch.setattr(type(host), "tools_available", lambda self: {"claude": True, "codex": True})
    host.preflight = type("P", (), {"check_tool": lambda self, tool: {"ok": False, "summary": "当前 0.100，需要 0.169 或更新。",
                                                                       "fix": "在终端运行 `codex update`。"}})()
    with pytest.raises(ValueError, match="codex update"):
        host.set_task_tool(USER, "codex")
    assert host.task_tool() == "claude"


def test_the_sign_in_screen_waits_for_the_user(office):
    host, _ = office
    terminal = ready(host)
    host.terminals._observe(terminal, "Choose how you want to use Codex. > 1. Sign in with ChatGPT".encode())
    assert terminal.awaiting_login and not host.terminals.can_inject(SECRETARY)
    assert host.terminals.listing()[0]["awaiting_login"] is True
    host.terminals.write(USER, SECRETARY, b"\r")                               # choosing an option: not a message
    assert terminal.awaiting_login and not terminal.prompted
    host.terminals._observe(terminal, "› Ask Codex to do anything".encode())  # signed in, at the input box
    assert not terminal.awaiting_login and terminal.signed_in_here


FAKE_SIGN_IN = r'''
import os, sys, time, tty
tty.setraw(0)
os.write(1, b"Welcome to Codex  1. Sign in with ChatGPT  Press enter to continue")
time.sleep(30)
'''


def test_hook_trust_waits_for_sign_in(tmp_path):
    fake = tmp_path / "codex"
    fake.write_text("#!" + sys.executable + " -I\n" + FAKE_SIGN_IN)
    fake.chmod(0o700)
    started = time.monotonic()
    assert codex.trust_own_hooks(fake, tmp_path, tmp_path / "hook", {"PATH": "/usr/bin"}, timeout=20) == "needs_login"
    assert time.monotonic() - started < 10


def test_codex_discovery_uses_chatgpt_bundle_after_terminal_paths(tmp_path):
    home = tmp_path / "home"
    bundled = tmp_path / "Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
    terminal = tmp_path / "bin/codex"
    env = {"HOME": str(home), "PATH": str(terminal.parent)}
    for path in (bundled, terminal):
        path.parent.mkdir(parents=True)
        path.touch(mode=0o755)
        assert codex.find(env) == path


@pytest.mark.parametrize("first,second", [("claude", "codex"), ("codex", "claude")])
def test_secretary_handoff_only_on_tool_change(office, first, second):
    host, _ = office
    pending = lambda: [e for e in host.store.pending() if e.kind == "secretary.handoff"]
    host._set_secretary_tool(first)
    host._set_secretary_tool(first)
    assert not pending()
    host._set_secretary_tool(second)
    host._set_secretary_tool(second)
    assert [e.payload["tool"] for e in pending()] == [second]
    host._set_secretary_tool(first)
    assert [e.payload["tool"] for e in pending()] == [first]


def test_handoff_waits_for_draft_then_gets_its_own_read_only_turn(office, monkeypatch):
    import asyncio
    from attention.runtime.inbox import Inbox
    from test_secretary_terminal import secretary_context
    host, _ = office
    terminal = ready(host)
    host._set_secretary_tool("codex")
    host._set_secretary_tool("claude")
    event = next(e for e in host.store.pending() if e.kind == "secretary.handoff")
    user_message = Inbox(host.store).receive_user_message("new message", USER)
    terminal.user_draft_pending = True
    assert asyncio.run(host._advance(host.store.pending()))["waiting"] == "secretary_busy"
    terminal.user_draft_pending = False
    for flag in ("awaiting_trust", "awaiting_login"):
        setattr(terminal, flag, True)
        assert asyncio.run(host._advance(host.store.pending()))["waiting"] == "secretary_busy"
        assert event.event_id in [e.event_id for e in host.store.pending()]
        setattr(terminal, flag, False)
    terminal.last_activity = time.time() - 5
    delivered = []
    async def capture(key, line, ids, note):
        delivered.append((line, ids, note))
    monkeypatch.setattr(host.terminals, "inject", capture)
    assert asyncio.run(host._advance(host.store.pending()))["delivered"] == [event.event_id]
    line, ids, note = delivered[0]
    assert "接手" in line and "get_execution" in note and "waiting_count" in note
    assert user_message in [e.event_id for e in host.store.pending()]
    ctx = secretary_context(host)
    assert host.policy.check(ctx, "get_overview", {}).verdict == "allow"
    assert host.policy.check(ctx, "publish_home", {}).verdict == "deny"


def test_switch_opens_new_terminal_and_delivers_handoff(office, tmp_path, monkeypatch):
    from test_codex_sessions import FAKE_CODEX_HOOKS
    host, _ = office
    fake = tmp_path / "codex"
    fake.write_text("#!" + sys.executable + " -I\n" + FAKE_CODEX_HOOKS)
    fake.chmod(0o700)
    monkeypatch.setattr(codex, "find", lambda env: fake)
    monkeypatch.setattr(type(host), "tools_available", lambda self: {"claude": True, "codex": True})
    monkeypatch.setattr(type(host), "_codex_hooks_ready", lambda self: True)
    ready(host)
    for tool in ("codex", "claude"):
        previous = host.terminals.get(SECRETARY)
        host.set_task_tool(USER, tool)
        assert wait_for(lambda: not previous.alive(), host)
        tick(host)
        def handed_over():
            tick(host)
            terminal = host.terminals.get(SECRETARY)
            return terminal and terminal.tool == tool and "正在接手你的事项" in screen(host) and not host.secretary_busy()
        assert wait_for(handed_over, host)
        with host.store.transaction() as db:
            assert db.execute("SELECT count(*) FROM inbox_events WHERE kind='secretary.handoff' "
                              "AND state='processed' AND json_extract(payload_json,'$.tool')=?", (tool,)).fetchone()[0] == 1


def test_old_secretary_draft_still_blocks_switch(office, monkeypatch):
    from attention.goals.secretary import SecretaryBusy
    host, _ = office
    terminal = ready(host)
    host.terminals.write(USER, SECRETARY, b"keep my draft")
    terminal.last_user_input -= 3600
    monkeypatch.setattr(type(host), "tools_available", lambda self: {"claude": True, "codex": True})
    with pytest.raises(SecretaryBusy):
        host.set_task_tool(USER, "codex")
    assert host.terminals.get(SECRETARY) is terminal
    assert terminal.user_draft_pending and host.task_tool() == "claude"


def test_codex_first_host_can_switch_to_a_later_desktop_claude(case, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from attention.api.routes import create_app
    from attention.agents.user_claude import CLI_MARK, ENV_MARK, UserClaude
    from attention.contracts import RuntimeSettings
    from attention.daemon import build_host
    from test_codex_sessions import FAKE_CODEX_HOOKS
    from test_secretary_terminal import FAKE_CLAUDE

    monkeypatch.setattr("attention.agents.user_claude.SYSTEM_BIN_DIRS", ())
    binary_dir = tmp_path / "bin"
    binary_dir.mkdir()
    initial = binary_dir / "codex"
    initial.write_text("#!" + sys.executable + " -I\nif __import__('sys').argv[1:] == ['--version']:\n"
                       "    print('codex-cli 0.174.0'); raise SystemExit\n" + FAKE_CODEX_HOOKS)
    initial.chmod(0o700)
    def shell(*args, **kwargs):   # the stand-in Claude needs CLAUDE_CONFIG_DIR: without it, it died right after READY
        return SimpleNamespace(stdout=f"{ENV_MARK}\nHOME={tmp_path}\0CLAUDE_CONFIG_DIR={tmp_path}/claude-home\0PATH={binary_dir}:/usr/bin:/bin\0\n{CLI_MARK}\n")
    user = UserClaude(run=shell, base_env={"HOME": str(tmp_path)})
    settings = RuntimeSettings()
    host = build_host(case.paths, settings, user_claude=user)
    try:
        create_app(host, case.paths, settings).state.auth.bind_origin("http://127.0.0.1:8765")
        monkeypatch.setattr(host, "_codex_hooks_ready", lambda: True)
        assert host.tools_available() == {"codex": True, "claude": False}
        host.set_task_tool(USER, "codex")
        tick(host)
        assert wait_for(lambda: "READY" in screen(host), host)
        old = host.terminals.get(SECRETARY)
        cli = tmp_path / "Library/Application Support/Claude/claude-code/2.1.341/build/claude.app/Contents/MacOS/claude"
        cli.parent.mkdir(parents=True)
        cli.write_text("#!" + sys.executable + " -I\n" + FAKE_CLAUDE)
        cli.chmod(0o700)
        assert host.recheck_tools() == {"codex": True, "claude": True}
        host.set_task_tool(USER, "claude")
        def reopened():                                    # the old one may still be exiting; the Host keeps trying
            tick(host)
            return host.terminals.get(SECRETARY) not in (None, old) and "READY" in screen(host)
        assert wait_for(reopened, host)
        terminal = host.terminals.get(SECRETARY)
        assert terminal.tool == "claude" and Path(terminal.process.args[0]) == cli
        assert not wait_for(lambda: not terminal.alive(), host, seconds=1)   # and it stays open
        assert any(e.kind == "secretary.handoff" for e in host.store.pending())
    finally:
        host.terminals.close_now()
        host.store.close()


def test_every_usual_way_of_emptying_the_input_box_clears_the_draft(office):
    """Missed ones left a draft that held Host messages back and paused the badge's clock for good."""
    host, _ = office
    terminal = ready(host)
    for typed, cleared in [(b"hello", b"\x1b\x1b"),                 # Esc Esc (Claude clears its input)
                           (b"hello world", b"\x17\x17"),           # Ctrl-W twice, a word each
                           (b"hello world", b"\x1b\x7f\x1b\x7f"),   # Option-Backspace twice
                           (b"hi", b"\x7f\x7f")]:
        host.terminals.write(USER, SECRETARY, typed)
        assert terminal.user_draft_pending
        host.terminals.write(USER, SECRETARY, cleared)
        assert not terminal.user_draft_pending and terminal.draft == "", (typed, cleared, terminal.draft)
    host.terminals.write(USER, SECRETARY, b"hello world\x17")
    assert terminal.draft == "hello "                                # one word gone, the rest still a draft
    host.terminals.write(USER, SECRETARY, b"\x15")
