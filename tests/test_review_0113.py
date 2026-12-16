"""What an independent review of the changes since 0.1.12 found (2026-12-15), one test per scenario."""
import json
import time

import pytest

from attention.agents.terminals import LOGIN_ERROR
from attention.api.actionable import actionable
from attention.goals.decisions import chat_prefix
from test_codex_turn_errors import BUSY, OTHER, case as codex_case, complete, stamp, start_record  # noqa: F401
from test_question_in_chat import pending, request_delete, say, secretary_terminal
from test_progress_requests import fixture
from test_secretary_terminal import USER, office, ready_secretary  # noqa: F401

MENU = " ❯ /login  Login  Select login method:  ❯ 1. Claude account with subscription  esc to cancel"


def mark(path, kind, turn="t1", offset=0.0):
    with path.open("a") as record:
        record.write(json.dumps({"timestamp": stamp(offset), "type": "event_msg", "payload": {"type": kind, "turn_id": turn}}) + "\n")


def asked(path, text):
    with path.open("a") as record:
        record.write(json.dumps({"timestamp": stamp(), "type": "response_item", "payload": {
            "type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}}) + "\n")


def quiet(host, terminal, seconds=200):
    host.terminals._drain = lambda terminal: None                      # the stand-in tool's own start-up output isn't Codex's
    terminal.last_hook_at = terminal.last_activity = time.time() - seconds
    terminal.fallback_checked_at = 0.0


def hook(terminal, **payload):
    with open(terminal.hook_file, "a") as log:
        log.write(json.dumps({"session_id": terminal.session_id, **payload}) + "\n")


# ---- 1: a quiet sign-in menu is not a finished turn
def test_a_quiet_codex_sign_in_menu_keeps_its_hold(codex_case):
    host, terminal, record = codex_case
    record.unlink()
    host.terminals._observe(terminal, b"Welcome to Codex  > 1. Sign in with ChatGPT  2. Sign in with Device Code")
    assert terminal.awaiting_login
    quiet(host, terminal)
    host.terminals.poll()
    assert terminal.awaiting_login and host.terminals._hold_reason(terminal) == "login" and not terminal.answered


# ---- 2: an unknown session must still come to an end
def test_a_turn_of_an_unidentified_codex_session_still_ends(codex_case):
    host, terminal, record = codex_case
    start_record(record.parents[4], OTHER, terminal.cwd)              # two it could be: not guessed
    terminal.session_id, terminal.codex_hooks, terminal.opened_at = None, False, time.time() - 5
    quiet(host, terminal)
    host.terminals.poll()
    assert terminal.idle and terminal.session_id is None


# ---- 3: a stalled turn isn't over, and its late failure isn't the next turn's
def test_codexs_record_says_whether_a_quiet_turn_is_over(codex_case):
    host, terminal, record = codex_case
    mark(record, "task_started")
    quiet(host, terminal)
    host.terminals.poll()
    assert not terminal.idle                                           # still working, however quiet
    complete(record)                                                   # its report never came
    quiet(host, terminal)
    host.terminals.poll()
    assert terminal.idle and terminal.failures == 0


def test_an_interrupted_codex_turn_is_over(codex_case):
    host, terminal, record = codex_case
    mark(record, "task_started")
    mark(record, "turn_aborted")
    quiet(host, terminal)
    host.terminals.poll()
    assert terminal.idle


def test_a_late_failure_is_not_charged_to_the_next_turn(codex_case):
    host, terminal, record = codex_case
    terminal.opened_at = time.time() - 100
    terminal.idle = True                                               # turn 1 was ended some other way
    complete(record, "t1", error=BUSY, offset=-20)
    host.terminals.write(USER, terminal.key, "下一件事".encode())
    host.terminals.write(USER, terminal.key, b"\r")
    terminal.idle = False
    mark(record, "task_started", "t2")
    host.terminals.poll()
    assert not terminal.idle and terminal.failures == 0


# ---- 4: somebody else's session in the same folder
def test_a_session_that_was_not_given_our_words_is_not_ours(codex_case):
    host, terminal, record = codex_case
    terminal.session_id, terminal.codex_hooks, terminal.opened_at = None, False, time.time() - 5
    terminal.first_words = "查一下航班"
    asked(record, "帮我看看这个 bug")
    assert host.terminals._codex_record(terminal) is None and terminal.session_id is None
    other = start_record(record.parents[4], OTHER, terminal.cwd)
    asked(other, "<environment_context>x</environment_context>")
    asked(other, "查一下航班")
    terminal.codex_looked_at = 0
    assert host.terminals._codex_record(terminal) == other and terminal.session_id == OTHER


def test_no_session_is_looked_for_before_anything_was_said(codex_case):
    host, terminal, record = codex_case
    terminal.session_id, terminal.opened_at, terminal.first_words = None, time.time() - 5, None
    asked(record, "帮我看看这个 bug")
    assert host.terminals._codex_record(terminal) is None and terminal.session_id is None


# ---- 5: /login typed while a turn runs
def test_a_login_queued_behind_a_turn_opens_its_menu_later(office):
    host, _ = office
    terminal = ready_secretary(host)
    terminal.answered, terminal.idle = True, False
    host.terminals.write(USER, terminal.key, b"/login\r")
    terminal.last_user_input = time.time() - 300
    terminal.idle = True
    host.terminals._observe(terminal, MENU.encode())
    assert terminal.awaiting_login and terminal.login_retry_at == float("inf")


def test_a_failure_read_after_the_menu_opened_keeps_the_menu_hold(office):
    host, _ = office
    terminal = ready_secretary(host)
    host.terminals._observe(terminal, MENU.encode())
    host.terminals._turn_failed(terminal, LOGIN_ERROR)
    assert terminal.login_retry_at == float("inf")
    host.terminals._observe(terminal, b"Login interrupted")            # cancelled: now it is simply signed out
    assert terminal.awaiting_login and terminal.login_retry_at < time.time() + 3600


# ---- 11: the menu's words in an old conversation
@pytest.mark.parametrize("text", ["秘书说过 Select login method 和 Sign in with ChatGPT 这两个词",
                                  MENU + " ─── ❯  ⏵⏵ bypass permissions on (shift+tab to cycle)"])
def test_a_resumed_conversation_about_signing_in_is_not_the_menu(office, text):
    host, _ = office
    terminal = ready_secretary(host)
    terminal.answered = False
    host.terminals._observe(terminal, text.encode())
    assert not terminal.awaiting_login


# ---- 6: the answer survives a failed turn
def closed_event(host, ident):
    with host.store.transaction() as db:
        return db.execute("SELECT state FROM inbox_events WHERE kind='user.decision.resolved' AND "
                          "json_extract(payload_json,'$.decision_id')=?", (ident,)).fetchone()[0]


@pytest.mark.parametrize("failed,state", [(True, "pending"), (False, "processed")])
def test_an_answer_is_given_again_when_its_turn_failed(case, failed, state):
    host, item, ident, sec, worker, terminal = fixture(case)
    try:
        question = host._item_decision(sec, "先投哪个平台？", {}, item["id"])["decision_id"]
        chat = secretary_terminal()
        host.terminals._record_prompt(chat, chat_prefix("先投哪个平台？", "zh") + "SSRN", host_typed=False)
        assert pending(host)[question] == "resolved" and closed_event(host, question) == "processed"
        if failed:
            chat.__dict__.update(failures=0, inflight=[], delivery_id=None)
            host.terminals.on_turn_failure = None
            host.terminals._turn_failed(chat, "the network is down")
        else:
            host.terminals._answers_settled(chat, failed=False)
        assert closed_event(host, question) == state and not chat.answers
    finally:
        host.terminals.terminals.clear(); host.store.close()


# ---- 7: which question the words answer
def test_only_questions_with_an_answer_close(case):
    host, item, ident, sec, worker, terminal = fixture(case)
    try:
        ask = lambda text: host._item_decision(sec, text, {}, item["id"])["decision_id"]
        one, two = ask("问题一？"), ask("问题二？")
        send = lambda text: host.terminals._record_prompt(secretary_terminal(), text, host_typed=False)
        send(chat_prefix("问题一？", "zh"))
        assert set(pending(host).values()) == {"pending"}              # nothing was answered
        send(chat_prefix("问题一？", "zh") + chat_prefix("问题二？", "zh") + "选乙")
        assert pending(host) == {one: "pending", two: "resolved"}
        with host.store.transaction() as db:
            assert json.loads(db.execute("SELECT answer_json FROM decisions WHERE decision_id=?", (two,)).fetchone()[0])["text"] == "选乙"
    finally:
        host.terminals.terminals.clear(); host.store.close()


def test_questions_that_look_the_same_once_shortened_are_left_to_the_secretary(case):
    host, item, ident, sec, worker, terminal = fixture(case)
    try:
        long = "很长的问题" * 12
        ask = lambda text: host._item_decision(sec, text, {}, item["id"])["decision_id"]
        ask(long + "甲？"), ask(long + "乙？")
        host.terminals._record_prompt(secretary_terminal(), chat_prefix(long + "乙？", "zh") + "好", host_typed=False)
        assert set(pending(host).values()) == {"pending"}
    finally:
        host.terminals.terminals.clear(); host.store.close()


# ---- 9: a pasted line break is not Enter
def test_pasting_lines_into_codex_is_not_sending(codex_case):
    host, terminal, record = codex_case
    terminal.codex_hooks, terminal.idle = False, True
    seen = []
    host.terminals._record_prompt = lambda t, text, host_typed: seen.append(text)
    host.terminals.write(USER, terminal.key, "这个算完成\r".encode())
    terminal.idle = True
    host.terminals.write(USER, terminal.key, "\x1b[200~第一行\r第二行\x1b[201~".encode())
    assert seen == ["这个算完成"] and terminal.idle and terminal.user_draft_pending
    host.terminals.write(USER, terminal.key, b"\r")
    assert seen == ["这个算完成", "第一行 第二行"]


# ---- 10: an old error line drawn again
def test_an_old_error_line_does_not_fail_a_running_codex_turn(codex_case):
    host, terminal, record = codex_case
    mark(record, "task_started", "t2")
    host.terminals._observe(terminal, "■ unexpected status 401 Unauthorized: nope\r\n".encode())
    terminal.screen_error = (terminal.screen_error[0], time.time() - 60)
    host.terminals.poll()
    assert not terminal.idle and terminal.failures == 0 and not terminal.awaiting_login


# ---- 12: two kinds of question on one item
def test_a_delete_confirmation_is_not_answered_as_the_other_question(case):
    host, item, ident, sec, worker, terminal = fixture(case)
    try:
        request_delete(host, item["id"], [say(host, "删掉 Work")])
        host._item_decision(sec, "先投哪个平台？", {}, item["id"])
        row = next(row for row in actionable(host)["waiting_items"] if row["item_id"] == item["id"])
        assert "question" not in row or row["question"] == row["description"]
    finally:
        host.terminals.terminals.clear(); host.store.close()


def test_a_second_question_without_a_proposal_gets_its_own_card(case):
    host, item, ident, sec, worker, terminal = fixture(case)
    try:
        ask = lambda text: host._item_decision(sec, text, {}, item["id"])["decision_id"]
        one = ask("问题一？")
        assert ask("问题二？") != one and ask("问题一？") == one
    finally:
        host.terminals.terminals.clear(); host.store.close()


def test_an_answered_turn_ends_the_wait_after_a_failure(codex_case):
    host, terminal, record = codex_case
    terminal.retry_after = time.time() + 500
    hook(terminal, hook_event_name="Stop")
    host.terminals.poll()
    assert terminal.idle and terminal.retry_after == 0


def test_asking_how_it_goes_is_not_new_work(case):
    """Only new work takes a result back from the user who is reading it."""
    import asyncio
    host, item, ident, sec, worker, terminal = fixture(case)
    try:
        said = []

        async def inject(key, text, event_ids=(), note=None, new_work=True):
            said.append(new_work)
        host.terminals.inject = inject
        host.progress_requests.ask(sec, ident, "做到哪了？", "how-1")
        asyncio.run(host.progress_requests.deliver())
        assert said == [False]
    finally:
        host.terminals.terminals.clear(); host.store.close()
