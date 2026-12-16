"""User 2026-12-15: after an update, 去推进 on a task that had already answered typed 「📋 推进：…」 by itself, so the
finished work was done over and its result went back to the home page. Quitting or updating marks a task stopped only
when it was in the middle of something; any other one just gets its window back."""
import asyncio

import pytest

from attention.contracts import ActorContext
from attention.lifecycle import clear_stop, stop_work
from attention.runtime.inbox import Inbox
from test_secretary_terminal import office, screen, wait_for

USER = ActorContext(kind="user", actor_id="ui")


def open_task(host):
    """A task whose window is open and whose first turn is over."""
    ref = Inbox(host.store).receive_user_message("查会议笔记工具", USER)
    item = host.ledger.create_item({"title": "查会议笔记工具", "stage": "in_progress"}, USER, [ref])
    key = asyncio.run(host.open_task_session(USER, item["id"]))["terminal"]
    terminal = host.terminals.get(key)
    assert wait_for(lambda: terminal.turns >= 1 and terminal.idle and not terminal.queue, host)
    return item, key, terminal


def restart(host):
    asyncio.run(stop_work(host))
    clear_stop(host, USER)
    host.supervisor.user_stopping = False


def reopen(host, item, key):
    assert asyncio.run(host.open_task_session(USER, item["id"]))["terminal"] == key
    terminal = host.terminals.get(key)
    assert wait_for(lambda: "READY" in screen(host, key), host)
    return terminal


def test_a_task_that_had_answered_just_gets_its_window_back(office):
    host, _ = office
    item, key, terminal = open_task(host)
    session = terminal.session_id
    restart(host)
    assert host.executions.get(key)["state"] != "stopped"
    again = reopen(host, item, key)
    assert again is not terminal and again.session_id == session      # the same conversation
    assert not again.queue and not again.prompted                     # and nothing said on its own
    assert not wait_for(lambda: again.turns > 0, host, seconds=1.5)


def test_a_window_reopened_and_left_alone_is_not_stopped_either(office):
    """Opening a window writes 'running' on the task although nothing was asked: that isn't work."""
    host, _ = office
    item, key, _ = open_task(host)
    restart(host)
    reopen(host, item, key)
    assert host.executions.get(key)["state"] == "running"
    restart(host)
    assert host.executions.get(key)["state"] != "stopped"


def test_a_task_whose_window_was_closed_before_is_not_stopped(office):
    host, _ = office
    item, key, _ = open_task(host)
    restart(host)
    reopen(host, item, key)
    host.terminals.close_now(key)
    restart(host)
    assert host.executions.get(key)["state"] != "stopped"


def working(terminal): terminal.idle = False
def asking_permission(terminal): terminal.idle, terminal.waiting_on_user = False, True
def holding_a_message(terminal): terminal.queue.append(("📋 秘书：再查一项", "说明"))
def failed(terminal): terminal.failures = 1


@pytest.mark.parametrize("situation", [working, asking_permission, holding_a_message, failed])
def test_a_task_cut_off_in_the_middle_is_stopped_and_picks_its_work_up_again(office, situation):
    host, _ = office
    item, key, terminal = open_task(host)
    situation(terminal)
    restart(host)
    assert host.executions.get(key)["state"] == "stopped"
    again = reopen(host, item, key)
    assert wait_for(lambda: again.turns >= 1, host)
    assert "推进：查会议笔记工具" in screen(host, key)


def test_the_secretary_is_not_told_an_answered_task_was_interrupted(office):
    host, _ = office
    item, key, _ = open_task(host)
    before = len(host.executions.reports(key, limit=20))
    restart(host)
    asyncio.run(host.supervisor.reconcile())
    asyncio.run(host._advance(host.store.pending()))
    assert len(host.executions.reports(key, limit=20)) == before


def test_research_the_secretary_started_and_has_not_delivered_is_still_stopped(office):
    host, _ = office
    item, key, _ = open_task(host)
    host.initiatives._update(host.executions.get(key), initiative="pre_research")
    restart(host)
    assert host.executions.get(key)["state"] == "stopped"
