"""Task sessions on Codex: started like the user's own `codex`, answered terminal queries, turn ends via notify."""
import asyncio
import json
from pathlib import Path
import sys
import time
import os

import pytest

from attention.agents import codex
from test_secretary_terminal import USER, dispatch, office, screen, tick, wait_for  # noqa: F401  (fixture)

# Behaves like Codex for what Attention relies on: it asks the terminal for its colours and waits for the answer,
# runs the configured `notify` program after each turn with the session's thread-id, and echoes what it was told.
FAKE_CODEX = r'''
import json, os, subprocess, sys, termios, tty
args = sys.argv[1:]
values = [args[i + 1] for i, a in enumerate(args) if a == "-c"]
notify = next(json.loads(v.split("=", 1)[1]) for v in values if v.startswith("notify="))
thread = args[args.index("resume") + 1] if "resume" in args else "thread-0001-abcd"
tty.setraw(0)
os.write(1, b"\x1b]10;?\x1b\\\x1b]11;?\x1b\\")
answer = b""
while answer.count(b"rgb:") < 2:          # like Codex: nothing happens until the terminal answers
    answer += os.read(0, 256)
os.write(1, ("READY argv=" + json.dumps(args) + "\r\n").encode())
def turn(text):
    os.write(1, ("did: " + text + "\r\n").encode())
    subprocess.run([*notify, json.dumps({"type": "agent-turn-complete", "thread-id": thread, "input-messages": [text]})])
prompt = args[-1] if args and not args[-1].startswith("-") and args[-2] not in ("-c", "-C", "resume") else ""
if prompt:
    turn(prompt)
line = b""
while True:
    chunk = os.read(0, 4096)
    if not chunk:
        break
    line += chunk
    while b"\r" in line:
        text, line = line.split(b"\r", 1)
        text = text.replace(b"\x1b[200~", b"").replace(b"\x1b[201~", b"").decode("utf-8", "replace").strip()
        if text:
            turn(text)
'''



def ready_argv(host, *key):
    """The fake prints its argv on one READY line; wait until that whole line is on screen, then parse it."""
    found = {}
    def complete():
        text = screen(host, *key)
        if "READY argv=" not in text:
            return False
        line = text.split("READY argv=")[-1]
        if "\n" not in line:
            return False
        try:
            found["argv"] = json.loads(line.splitlines()[0])
        except ValueError:
            return False
        return True
    assert wait_for(complete, host)
    return found["argv"]

def test_the_command_line_starts_codex_like_the_users_own(tmp_path):
    mcp = tmp_path / "mcp.json"
    mcp.write_text(json.dumps({"mcpServers": {"attention": {"command": "/bin/backend", "args": ["mcp-stdio"]}}}))
    hook = tmp_path / "stop.jsonl"
    argv = codex.argv(Path("/bin/codex"), tmp_path, mcp, hook, instructions="交接：做结账页", prompt="📋 推进：结账页")
    assert argv[0] == "/bin/codex" and argv[argv.index("-C") + 1] == str(tmp_path) and argv[-1] == "📋 推进：结账页"
    settings = [argv[i + 1] for i, part in enumerate(argv) if part == "-c"]
    assert any(value.startswith("mcp_servers.attention=") and 'default_tools_approval_mode="approve"' in value for value in settings)
    assert any(value.startswith("developer_instructions=") and "交接：做结账页" in value for value in settings)
    assert "--dangerously-bypass-approvals-and-sandbox" in argv                 # Attention's own folder: no prompts
    assert "check_for_update_on_startup=false" in settings                     # no update menu in front of the session
    assert 'project_doc_fallback_filenames=["CLAUDE.md"]' in settings          # a project's CLAUDE.md still counts
    project = codex.argv(Path("/bin/codex"), tmp_path, mcp, hook, session_id="thread-0001-abcd", project=True)
    assert project[1:3] == ["resume", "thread-0001-abcd"]
    assert "--dangerously-bypass-approvals-and-sandbox" not in project          # a project: the user's own settings
    assert codex.turn_ended({"type": "agent-turn-complete", "thread-id": "t-1", "turn-id": "u-1"}) == {"hook_event_name": "Stop", "session_id": "t-1", "turn_id": "u-1"}


def test_a_codex_task_session_starts_answers_its_terminal_and_reports_turn_ends(office, tmp_path, monkeypatch):
    host, clock = office
    fake = tmp_path / "codex"
    fake.write_text("#!" + sys.executable + " -I\n" + FAKE_CODEX)
    fake.chmod(0o700)
    monkeypatch.setattr(codex, "find", lambda env: fake)
    monkeypatch.setattr(type(host), "tools_available", lambda self: {"claude": True, "codex": True})
    monkeypatch.setattr(type(host), "_codex_hooks_ready", lambda self: True)
    host.set_task_tool(USER, "codex")                       # the secretary and new tasks now run on Codex
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    from attention.runtime.inbox import Inbox
    ref = Inbox(host.store).receive_user_message("research this", USER)
    item = host.ledger.create_item({"title": "Research"}, USER, [ref])
    ident = dispatch(host, item["id"], "Compare winners")
    assert host.executions.get(ident)["tool"] == "codex"
    # The fake waits for the colour answers before it prints anything: seeing READY means the Host answered them.
    assert wait_for(lambda: "READY" in screen(host, ident), host)
    argv = ready_argv(host, ident)
    assert "Compare winners" in next(v for v in argv if v.startswith("developer_instructions="))   # the brief, off screen
    assert argv[-1].startswith("📋")                                                             # one short line on screen
    terminal = host.terminals.get(ident)
    assert wait_for(lambda: terminal.idle and terminal.session_id == "thread-0001-abcd", host)  # notify ended the turn
    host.terminals.write(USER, ident, b"keep going\r")
    assert not terminal.idle                                                                    # typed text started a turn
    assert wait_for(lambda: terminal.idle and "did: keep going" in screen(host, ident), host)
    host.terminals.write(USER, ident, b"\r")
    assert terminal.idle                                                                        # an empty Enter did not
    host.terminals.write(USER, ident, b"/model\r")
    assert terminal.idle                                                                        # nor does a /command


def test_a_task_moves_to_codex_with_its_progress(office, tmp_path, monkeypatch):
    host, clock = office
    fake = tmp_path / "codex"
    fake.write_text("#!" + sys.executable + " -I\n" + FAKE_CODEX)
    fake.chmod(0o700)
    monkeypatch.setattr(codex, "find", lambda env: fake)
    monkeypatch.setattr(type(host), "tools_available", lambda self: {"claude": True, "codex": True})
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    from attention.runtime.inbox import Inbox
    ref = Inbox(host.store).receive_user_message("research this", USER)
    item = host.ledger.create_item({"title": "Research"}, USER, [ref])
    old = dispatch(host, item["id"], "Compare winners")                       # started on Claude Code
    assert host.executions.get(old)["tool"] == "claude"
    with host.store.transaction() as connection:
        connection.execute("UPDATE executions SET summary='已经比较了两家' WHERE execution_id=?", (old,))
    moved = asyncio.run(host.switch_task_tool(USER, item["id"], "codex"))
    assert moved["tool"] == "codex" and moved["terminal"] != old
    assert host.executions.get(old)["state"] == "stopped"                     # the task keeps one session
    assert wait_for(lambda: "READY" in screen(host, moved["terminal"]), host)
    argv = ready_argv(host, moved["terminal"])
    brief = next(v for v in argv if v.startswith("developer_instructions="))
    assert "之前是用 Claude Code 做的" in brief and "已经比较了两家" in brief
    with pytest.raises(ValueError, match="already uses"):
        asyncio.run(host.switch_task_tool(USER, item["id"], "codex"))


def test_the_recent_conversation_is_read_from_either_tools_record(office, tmp_path, monkeypatch):
    host, clock = office
    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text("\n".join(json.dumps(line) for line in [
        {"type": "response_item", "payload": {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "rules"}]}},
        {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "<environment_context>x</environment_context>"}]}},
        {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "比较一下三家"}]}},
        {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "A 最便宜"}]}},
    ]))
    monkeypatch.setattr(codex, "session_file", lambda env, sid: rollout)
    session = {"tool": "codex", "locator": {"session_id": "thread-1"}}
    assert host._transcript_excerpt(session) == "用户：比较一下三家\n助手：A 最便宜"
    claude_record = tmp_path / "claude.jsonl"
    claude_record.write_text("\n".join(json.dumps(line) for line in [
        {"type": "user", "message": {"role": "user", "content": "帮我订会议室"}},
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "name": "x"}, {"type": "text", "text": "订好了"}]}},
    ]))
    monkeypatch.setattr(host.adapter.user_claude, "session_file", lambda sid: claude_record)
    assert host._transcript_excerpt({"tool": "claude", "locator": {"session_id": "s-1"}}) == "用户：帮我订会议室\n助手：订好了"


def test_when_a_tasks_tool_is_gone_the_user_is_asked_and_can_move_it(office, tmp_path, monkeypatch):
    from attention.goals.secretary import ToolUnavailable
    from test_secretary_terminal import secretary_context
    host, clock = office
    fake = tmp_path / "codex"
    fake.write_text("#!" + sys.executable + " -I\n" + FAKE_CODEX)
    fake.chmod(0o700)
    monkeypatch.setattr(codex, "find", lambda env: fake)
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    from attention.runtime.inbox import Inbox
    ref = Inbox(host.store).receive_user_message("research this", USER)
    item = host.ledger.create_item({"title": "Research"}, USER, [ref])
    old = dispatch(host, item["id"], "Compare winners")                        # a Claude Code task
    monkeypatch.setattr(type(host), "tools_available", lambda self: {"claude": False, "codex": True})   # Claude removed
    with pytest.raises(ToolUnavailable) as gone:
        asyncio.run(host.open_task_session(USER, item["id"]))                  # "去推进" explains instead of failing
    assert gone.value.other == "codex" and gone.value.other_available
    with pytest.raises(PermissionError, match="move_task_to_tool"):                # the secretary asks the user first
        asyncio.run(host.dispatcher.call(secretary_context(host), "create_execution",
                                         {"item_id": item["id"], "objective": "Continue", "expected_outcome": "A brief",
                                          "requested_by": Inbox(host.store).receive_user_message("继续", USER)}))
    assert host.stranded_tasks() == {"claude": 1, "codex": 0}                  # Settings offers to move them all
    moved = asyncio.run(host.move_stranded(USER, "codex"))
    assert moved["moved"] == [item["id"]] and host.executions.get(old)["state"] == "stopped"
    assert host._task_session(item["id"])["tool"] == "codex" and host.stranded_tasks() == {"claude": 0, "codex": 0}


# Codex with Attention's hooks: on each message it runs the UserPromptSubmit hook (showing any hidden note it returns,
# as the model would receive it) and, when the turn ends, the Stop hook.
FAKE_CODEX_HOOKS = FAKE_CODEX.replace('''def turn(text):''', '''import re as _re
hook_cmds = {m.group(1): m.group(2) for v in values for m in [_re.match(r'hooks\\.(\\w+)=\\[\\{hooks=\\[\\{type="command",command="([^"]+)"', v)] if m}
def hook(event, **extra):
    if event not in hook_cmds:
        return ""
    out = subprocess.run([hook_cmds[event]], input=json.dumps({"hook_event_name": event, "session_id": thread, "turn_id": "turn-" + str(len(extra.get("prompt", ""))), **extra}),
                         capture_output=True, text=True).stdout
    try:
        return json.loads(out)["hookSpecificOutput"]["additionalContext"]
    except Exception:
        return ""
def turn(text):
    note = hook("UserPromptSubmit", prompt=text)
    if note:
        os.write(1, ("hidden: " + note.replace(chr(10), " ") + "\\r\\n").encode())''').replace('''    subprocess.run([*notify, json.dumps({"type": "agent-turn-complete", "thread-id": thread, "input-messages": [text]})])''', '''    hook("Stop", prompt=text)
    subprocess.run([*notify, json.dumps({"type": "agent-turn-complete", "thread-id": thread, "turn-id": "turn-" + str(len(text)), "input-messages": [text]})])''')


def test_the_secretary_runs_on_codex_with_hidden_notes(office, tmp_path, monkeypatch):
    host, clock = office
    fake = tmp_path / "codex"
    fake.write_text("#!" + sys.executable + " -I\n" + FAKE_CODEX_HOOKS)
    fake.chmod(0o700)
    monkeypatch.setattr(codex, "find", lambda env: fake)
    monkeypatch.setattr(type(host), "tools_available", lambda self: {"claude": True, "codex": True})
    monkeypatch.setattr(type(host), "_codex_hooks_ready", lambda self: True)
    host.set_task_tool(USER, "codex")
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    terminal = host.terminals.get("secretary")
    assert terminal.tool == "codex" and terminal.codex_hooks
    argv = ready_argv(host)
    assert any(v.startswith("hooks.UserPromptSubmit=") for v in argv) and any(v.startswith("hooks.Stop=") for v in argv)
    rules = next(v for v in argv if v.startswith("developer_instructions="))
    assert "publish_home" in rules and "Messages that start with 📋" not in rules          # the secretary's own rules
    terminal.prompted, terminal.idle, terminal.opened_at = True, True, 0
    asyncio.run(host.terminals.inject("secretary", "⏰ 10:30 例行检查", note="详细：看一遍待办"))
    assert wait_for(lambda: "hidden: 详细：看一遍待办" in screen(host) and terminal.idle, host)   # the note, off the line
    assert not terminal.awaiting_submit                                                      # the hook confirmed it
    assert host._secretary_tool() == "codex"


def test_codex_trusts_only_attentions_own_hooks(tmp_path):
    """The throwaway trust session picks "Trust all" only when the review lists exactly Attention's two hooks."""
    def fake_with(count):
        script = tmp_path / f"codex-{count}"
        script.write_text("#!" + sys.executable + " -I\n" + r'''
import os, sys, time, tty
tty.setraw(0)
os.write(1, b"\x1b]10;?\x1b\\\x1b]11;?\x1b\\")
got = b""
while got.count(b"rgb:") < 2:
    got += os.read(0, 256)
os.write(1, b"> Ask Codex to do anything\r\n")
os.write(1, b"Hooks need review\r\n%d hooks are new or changed. Hooks can run outside the sandbox after you trust them.\r\n1. Review hooks 2. Trust all and continue 3. Continue without trusting\r\n" % ''' + str(count) + r''')
keys = b""
while b"\r" not in keys:
    keys += os.read(0, 64)
open(sys.argv[0] + ".chose", "wb").write(keys)
os.write(1, b"> Ask Codex to do anything\r\n")
time.sleep(30)
''')
        script.chmod(0o700)
        return script
    hooks = codex.hook_wrapper(tmp_path)
    ours = fake_with(2)
    assert codex.trust_own_hooks(ours, tmp_path, hooks, dict(os.environ), timeout=20) == "trusted"
    assert Path(str(ours) + ".chose").read_bytes() == b"\x1b[B\r"                           # "2. Trust all and continue"
    theirs = fake_with(3)
    assert codex.trust_own_hooks(theirs, tmp_path, hooks, dict(os.environ), timeout=20) == "needs_user"
    assert not Path(str(theirs) + ".chose").exists()                                         # never chose for the user


def test_mcp_servers_by_command_or_url_reach_codex(tmp_path):
    mcp = tmp_path / "mcp.json"
    mcp.write_text(json.dumps({"mcpServers": {
        "attention": {"command": "/bin/backend", "args": ["mcp-stdio"]},
        "notes": {"type": "http", "url": "https://mcp.example/notes", "headers": {"X-Team": "a"}},
        "broken": {"type": "sse"}}}))
    argv = codex.argv(Path("/bin/codex"), tmp_path, mcp, tmp_path / "h.jsonl")
    settings = [argv[i + 1] for i, part in enumerate(argv) if part == "-c"]
    assert any(v.startswith('mcp_servers.notes={url="https://mcp.example/notes",http_headers={X-Team="a"}') for v in settings)
    assert not any(v.startswith("mcp_servers.broken=") for v in settings)


def test_closing_a_session_with_unread_output_is_quick(office, tmp_path, monkeypatch):
    """A session leader that exits with output nobody has read yet stays in the kernel's exit until that output is
    read: not even SIGKILL moves it. Closing has to keep reading the terminal while it waits."""
    host, clock = office
    fake = tmp_path / "codex"
    fake.write_text("#!" + sys.executable + " -I\n" + FAKE_CODEX)
    fake.chmod(0o700)
    monkeypatch.setattr(codex, "find", lambda env: fake)
    monkeypatch.setattr(type(host), "tools_available", lambda self: {"claude": True, "codex": True})
    monkeypatch.setattr(type(host), "_codex_hooks_ready", lambda self: True)
    host.set_task_tool(USER, "codex")
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    from attention.runtime.inbox import Inbox
    item = host.ledger.create_item({"title": "Research"}, USER, [Inbox(host.store).receive_user_message("research this", USER)])
    ident = dispatch(host, item["id"], "Compare winners")
    terminal = host.terminals.get(ident)
    assert wait_for(lambda: terminal.idle and "READY" in screen(host, ident), host)
    host.terminals.write(USER, ident, b"one more thing\r")     # its answer is written but nothing polls before the close
    time.sleep(1)
    started = time.monotonic()
    host.terminals.close_now(ident)
    took = time.monotonic() - started
    assert terminal.process is None and terminal.exit_code is not None   # the exit is confirmed, not assumed
    assert "did: one more thing" in terminal.buffer.decode("utf-8", "replace")   # what it said last is kept
    assert took < 2.5, took
