"""User 2026-12-16: what Attention keeps about a task has to be right before anything is built on it.

1. Claude Code submits a "background command finished" notice the way it submits a typed message. It was kept as the
   user's own words: it counted as taking the task over, and could back an action that needs the user's word.
2. The task reported progress, the secretary mentioned it in chat within seconds, but the item kept an old next step for
   an hour and a half and an old summary for two weeks. A report now updates both by itself."""
import json

import pytest

from attention.contracts import ActorContext
from attention.runtime.inbox import Inbox
from test_progress_requests import USER, fixture
from test_taken_over_result import on_home, set_stage, worker_terminal

NOTICE = ("<task-notification>\n<task-id>b13uhw4fe</task-id>\n<output-file>/tmp/b13uhw4fe.output</output-file>\n"
          "<status>completed</status>\n<summary>Background command \"Run the tests\" completed (exit code 0)</summary>\n"
          "</task-notification>")


@pytest.fixture
def task(case):
    host, item, ident, sec, worker, terminal = fixture(case)
    yield host, item["id"], ident, sec, worker, worker_terminal(terminal)
    host.terminals.terminals.clear(); host.store.close()


def typed(host):
    with host.store.transaction() as db:
        return [json.loads(row[0])["text"] for row in
                db.execute("SELECT payload_json FROM inbox_events WHERE kind='user.typed' ORDER BY rowid")]


# ---- 1. notices are not the user's words ---------------------------------------------------------------------
def test_a_background_notice_is_not_kept_as_the_users_words(task):
    host, item, ident, sec, worker, terminal = task
    host.terminals._record_prompt(terminal, NOTICE, host_typed=False)
    host.terminals._record_prompt(terminal, NOTICE + "\n" + NOTICE, host_typed=False)
    assert typed(host) == []


def test_a_background_notice_does_not_take_the_task_over(task):
    host, item, ident, sec, worker, terminal = task
    host.turn_started(ident, by_user=False)
    set_stage(host, {"id": item}, "result_ready")
    host.terminals._record_prompt(terminal, NOTICE, host_typed=False)
    assert not host.user_turn(ident)
    assert on_home(host, {"id": item})


def test_a_background_notice_in_the_users_own_turn_leaves_it_theirs(task):
    host, item, ident, sec, worker, terminal = task
    host.terminals._record_prompt(terminal, "跑一下对比", host_typed=False)
    host.terminals._record_prompt(terminal, NOTICE, host_typed=False)
    assert host.user_turn(ident) and typed(host) == ["跑一下对比"]


def test_words_sent_along_with_a_notice_are_kept_without_it(task):
    host, item, ident, sec, worker, terminal = task
    host.terminals._record_prompt(terminal, NOTICE + "\n结果怎么样", host_typed=False)
    assert typed(host) == ["结果怎么样"] and host.user_turn(ident)


def test_asking_about_a_notice_is_still_the_user(task):
    host, item, ident, sec, worker, terminal = task
    host.terminals._record_prompt(terminal, "<task-notification> 这个标签是什么意思", host_typed=False)
    assert typed(host) == ["<task-notification> 这个标签是什么意思"]


# ---- 2. a report updates the item's next step and summary -----------------------------------------------------
@pytest.mark.parametrize("kind", ["milestone", "direction_changed", "blocked", "decision_needed", "result_ready"])
def test_a_report_updates_next_step_and_summary_and_nothing_else(task, kind):
    host, item, ident, sec, worker, terminal = task
    before = host.ledger.item(item)
    host._report_progress(worker, kind, "录音脚本写好了", "r1", next_action="上课前\n先试录 10 秒")
    after = host.ledger.item(item)
    assert (after["next_action"], after["summary"]) == ("上课前 先试录 10 秒", "录音脚本写好了")
    assert (after["stage"], after["title"]) == (before["stage"], before["title"])


def test_progress_after_a_waiting_result_updates_the_words_but_keeps_it_on_the_home_page(task):
    """The 2026-12-15 case: the item was waiting for the user, so even the secretary's sync refused the progress."""
    host, item, ident, sec, worker, terminal = task
    set_stage(host, {"id": item}, "result_ready")
    host._report_progress(worker, "milestone", "换成本地录音", "r1", next_action="先试录 10 秒")
    assert host.ledger.item(item)["next_action"] == "先试录 10 秒"
    assert on_home(host, {"id": item})


def test_starting_and_ending_a_turn_change_nothing(task):
    host, item, ident, sec, worker, terminal = task
    host._report_progress(worker, "milestone", "写好了", "r1", next_action="试录")
    for kind in ("started", "turn_completed"):
        host._report_progress(worker, kind, "一问一答", kind, next_action="别的")
    after = host.ledger.item(item)
    assert (after["next_action"], after["summary"]) == ("试录", "写好了")


def test_a_report_without_a_next_step_keeps_the_one_there(task):
    host, item, ident, sec, worker, terminal = task
    host._report_progress(worker, "milestone", "写好了", "r1", next_action="试录")
    host._report_progress(worker, "milestone", "搬了文件夹", "r2")
    after = host.ledger.item(item)
    assert (after["next_action"], after["summary"]) == ("试录", "搬了文件夹")


def test_a_done_item_keeps_its_result(task):
    host, item, ident, sec, worker, terminal = task
    ref = Inbox(host.store).receive_user_message("做完了", USER)
    host.ledger.update_item(item, {"stage": "completed", "next_action": "选了 Tactiq"}, host.ledger.item(item)["revision"], USER, [ref])
    host._report_progress(worker, "milestone", "又改了点", "r1", next_action="再看看")
    assert host.ledger.item(item)["next_action"] == "选了 Tactiq"


def test_a_late_older_report_does_not_overwrite_a_newer_one(task, case):
    host, item, ident, sec, worker, terminal = task
    def send(sequence, text):
        host.executions.receive(ident, {"event_key": text, "sequence": sequence, "kind": "milestone", "summary": text,
                                        "next_action": text, "occurred_at": case.clock.now().isoformat()})
    send(5, "新的"); send(3, "旧的")
    assert host.ledger.item(item)["next_action"] == "新的"


def test_two_sessions_on_one_item_leave_it_to_the_secretary(task):
    host, item, ident, sec, worker, terminal = task
    host.executions.create(item, "Another", "Result", USER, mode="managed")
    host._report_progress(worker, "milestone", "写好了", "r1", next_action="试录")
    assert host.ledger.item(item)["next_action"] == ""


def test_what_done_means_survives_the_first_report(task):
    host, item, ident, sec, worker, terminal = task
    ref = Inbox(host.store).receive_user_message("改一下", USER)
    host.ledger.update_item(item, {"summary": "做完是指：选定一个"}, host.ledger.item(item)["revision"], USER, [ref])
    host._report_progress(worker, "milestone", "比了三个", "r1")
    host._report_progress(worker, "milestone", "比了五个", "r2")
    after = host.ledger.item(item)
    assert (after["summary"], after["brief"]) == ("比了五个", "做完是指：选定一个")
    host.ledger.update_item(item, {"stage": "planned"}, after["revision"], USER, [ref])
    assert host.ledger.item(item)["brief"] == "做完是指：选定一个"
    handoff = host.executions.create(item, "Go on", "Result", USER, mode="managed")["handoff"]
    assert "做完是指：选定一个" in handoff["background"] and "比了五个" in handoff["background"]


def test_the_secretary_can_still_reword_and_set_the_stage(task, case):
    host, item, ident, sec, worker, terminal = task
    report = host._report_progress(worker, "result_ready", "做完了", "r1", next_action="看结果")
    assert host.progress_requests.sync_status(sec, ident, report["report_id"])["item"]["stage"] == "result_ready"
    ref = Inbox(host.store).receive_user_message("好", USER)
    host.ledger.update_item(item, {"next_action": "看对比表"}, host.ledger.item(item)["revision"],
                            ActorContext(kind="user", actor_id="ui"), [ref])
    assert host.ledger.item(item)["next_action"] == "看对比表"
