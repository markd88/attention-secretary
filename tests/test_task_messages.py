"""User 2026-12-21: quitting (or the Mac restarting) must not lose what the secretary handed to a task that was busy."""
import asyncio
import os
import signal
import time

import pytest

from attention.contracts import ActorContext, RunContext
from attention.lifecycle import clear_stop, stop_work
from attention.runtime.inbox import Inbox
from attention.runtime.task_messages import TaskMessages, missed
from test_secretary_terminal import office, screen, wait_for

USER = ActorContext(kind="user", actor_id="ui")
SECRETARY = RunContext(goal_id="__office__", run_id="r-main", actor_id="main", role="main", grant_id="__office__", fence=1)


@pytest.fixture
def busy(office):
    """A task in the middle of a turn, with one more request from the secretary behind it."""
    host, _ = office
    ref = Inbox(host.store).receive_user_message("查会议笔记工具", USER)
    item = host.ledger.create_item({"title": "查会议笔记工具", "stage": "in_progress"}, USER, [ref])
    key = asyncio.run(host.open_task_session(USER, item["id"]))["terminal"]
    terminal = host.terminals.get(key)
    assert wait_for(lambda: terminal.turns >= 1 and terminal.idle and not terminal.queue, host)
    assert waiting(host, key) == []          # the first message arrived: nothing left to keep
    terminal.idle = False
    asyncio.run(host._continue_execution(SECRETARY, key, "再比较一下价格", requested_by=ref))
    assert waiting(host, key) == ["再比较一下价格"]
    return host, item, key


def waiting(host, key):
    return [message["text"] for message in TaskMessages(host.store).waiting(key)]


def handed_over(host, key):
    """The hidden texts typed into a task, oldest first."""
    notes = []
    real = host.terminals.inject

    async def inject(ident, text, *args, note=None, **kwargs):
        if ident == key:
            notes.append(note)
        return await real(ident, text, *args, note=note, **kwargs)
    host.terminals.inject = inject
    return notes


def reopen(host, item, key):
    notes = handed_over(host, key)
    asyncio.run(host.open_task_session(USER, item["id"]))
    terminal = host.terminals.get(key)
    assert wait_for(lambda: terminal.turns >= 1 and terminal.idle, host)
    return notes


def test_a_queued_message_survives_quitting(busy):
    host, item, key = busy
    asyncio.run(stop_work(host))
    clear_stop(host, USER)
    host.supervisor.user_stopping = False
    assert host.executions.get(key)["state"] == "stopped" and waiting(host, key) == ["再比较一下价格"]
    notes = reopen(host, item, key)
    assert len(notes) == 1 and "再比较一下价格" in notes[0] and "explicitly continued" in notes[0]
    assert waiting(host, key) == []          # once only


def test_a_queued_message_survives_being_killed_before_anything_was_marked_stopped(busy):
    """The Mac didn't wait: the service never got to mark the task."""
    host, item, key = busy
    terminal = host.terminals.get(key)
    os.killpg(terminal.process.pid, signal.SIGKILL)
    terminal.process.wait()
    host.terminals.poll()
    host.terminals.terminals.clear()         # a new service knows only the database
    assert host.executions.get(key)["state"] == "running"
    notes = reopen(host, item, key)
    assert len(notes) == 1 and "再比较一下价格" in notes[0]
    assert waiting(host, key) == []


def test_stopping_twice_before_delivery_still_keeps_it_once(busy):
    host, item, key = busy
    for _ in range(2):
        asyncio.run(stop_work(host))
        clear_stop(host, USER)
        host.supervisor.user_stopping = False
        asyncio.run(host.open_task_session(USER, item["id"]))
        assert waiting(host, key) == ["再比较一下价格"]
    terminal = host.terminals.get(key)
    assert wait_for(lambda: terminal.turns >= 1 and terminal.idle, host)
    assert waiting(host, key) == []


def test_closing_the_task_on_purpose_drops_it(busy):
    host, _, key = busy
    host.terminals.close(USER, key)
    assert waiting(host, key) == []


def test_deleting_the_item_erases_it(busy):
    from attention.business.deletion import delete_item
    host, item, key = busy
    delete_item(host, item["id"], host.ledger.item(item["id"])["revision"], USER)
    assert waiting(host, key) == []


def test_moving_the_task_to_another_session_takes_it_along(busy):
    host, item, key = busy
    host.tools_available = lambda: {"claude": True, "codex": True}
    asked = []

    async def launch(execution, purpose, **_):
        asked.append(purpose)
    host._launch_execution = launch
    asyncio.run(host.switch_task_tool(USER, item["id"], "codex"))
    assert "再比较一下价格" in asked[0] and waiting(host, key) == []


def test_a_task_that_could_not_open_keeps_nothing(busy):
    host, _, key = busy
    host.terminals.close_now(key)

    def refuse(*_, **__):
        raise PermissionError("no")
    host.terminals.open = refuse
    ref = Inbox(host.store).receive_user_message("再查一项", USER)
    with pytest.raises(PermissionError):
        asyncio.run(host._continue_execution(SECRETARY, key, "再查一项", requested_by=ref))
    assert waiting(host, key) == ["再比较一下价格"]   # the refused one was reported to the secretary, the old one still waits


def test_what_is_said_anyway_is_not_repeated():
    messages = [{"text": "目标"}, {"text": "再查一项"}, {"text": "再查一项"}]
    assert missed(messages, known="目标").count("再查一项") == 1 and "目标" not in missed(messages, known="目标")
    assert missed(messages[:1], known="目标") == ""


def test_windows_are_closed_side_by_side(office):
    """Each took up to three seconds in turn; a Mac shutting down doesn't wait for a long row of them."""
    host, _ = office
    keys = []
    for number in range(3):
        ref = Inbox(host.store).receive_user_message(f"事 {number}", USER)
        item = host.ledger.create_item({"title": f"事 {number}"}, USER, [ref])
        keys.append(asyncio.run(host.open_task_session(USER, item["id"]))["terminal"])
    script = "import signal,time;signal.signal(15,lambda *a:(time.sleep(1.5),exit(0)));print('SLOW',flush=True);time.sleep(60)"
    import subprocess, sys
    for key in keys:
        terminal = host.terminals.get(key)
        os.killpg(terminal.process.pid, signal.SIGKILL)
        terminal.process.wait()
        terminal.process = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, start_new_session=True)
        assert terminal.process.stdout.readline() == b"SLOW\n"
    began = time.monotonic()
    host.terminals.close_now()
    assert time.monotonic() - began < 3.5     # one after another: 4.5


def test_a_message_for_the_users_own_session_survives_too(office, tmp_path):
    host, _ = office
    ref = Inbox(host.store).receive_user_message("我自己的会话", USER)
    item = host.ledger.create_item({"title": "我自己的会话"}, USER, [ref])
    execution = host.executions.link_user_session(item["id"], "f101295b-16d3-49b0-87ba-5723114cbad1", str(tmp_path), USER)
    key = execution["execution_id"]
    host._message_user_session(execution, "补一段测试")
    host.terminals.close_now()               # quitting before it was typed in
    host.terminals.terminals.clear()
    assert waiting(host, key) == ["补一段测试"]
    notes = handed_over(host, key)
    asyncio.run(host.reopen_execution_terminal(USER, key))
    asyncio.run(host.reopen_execution_terminal(USER, key))   # clicking twice doesn't hand it over twice
    terminal = host.terminals.get(key)
    assert wait_for(lambda: terminal.turns >= 1 and not terminal.queue, host)
    assert len(notes) == 1 and "补一段测试" in notes[0] and waiting(host, key) == []


@pytest.mark.parametrize("hooks", [False, True])
def test_codex_gets_it_as_its_first_words(office, hooks):
    """Codex takes the first message on its command line, not typed in."""
    from types import SimpleNamespace
    from attention.runtime.task_messages import TaskMessage
    host, _ = office
    ident = TaskMessages(host.store).save("e-1", "再查一项")
    given = {}

    def spawn(key, title, request, context, **launch):
        given.update(launch)
        return SimpleNamespace(key=key, codex_hooks=hooks, queue=[], arriving=(), process=SimpleNamespace(pid=1), role="worker")
    host.terminals._spawn, host.terminals._turn_by = spawn, lambda *_, **__: None
    host.supervisor._start_allowed = lambda request: True
    host.supervisor.quota.reserve = lambda request, user_initiated=False: SimpleNamespace(verdict="allow")
    request = SimpleNamespace(tool="codex", role="worker", goal_id="e-1", run_id="r-1", worker_id="e-1", grant_id="e-1", fence=1)
    terminal = host.terminals.open("e-1", "t", request, TaskMessage.of("📋 秘书：t", "再查一项", [ident]))
    assert given == {"prompt": "📋 秘书：t", "instructions": "再查一项"}
    assert waiting(host, "e-1") == (["再查一项"] if hooks else [])   # with hooks, its first turn beginning confirms it
    host.terminals._arrived(terminal)
    assert waiting(host, "e-1") == []
    host.terminals.terminals.clear()
