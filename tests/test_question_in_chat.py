"""User 2026-12-14 (#4): a question card is just the question. Clicking it opens the secretary chat with the start of
the answer filled in; the user answers there, and sending that answer closes the card."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from attention.api.actionable import actionable
from attention.business.deletion import request_delete
from attention.goals.decisions import chat_prefix
from attention.runtime.inbox import Inbox
from test_progress_requests import USER, fixture

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src/attention/resources/web"


def secretary_terminal():
    return SimpleNamespace(key="secretary", role="secretary", injected=[])


def pending(host):
    with host.store.transaction() as db:
        return {row[0]: row[1] for row in db.execute("SELECT decision_id,state FROM decisions")}


def test_sending_the_prefilled_answer_closes_the_question(case):
    host, item, ident, sec, worker, terminal = fixture(case)
    try:
        asked = host._item_decision(sec, "入职日期写 1 月 5 日还是 1 月 12 日？", {"recommendation": "1 月 5 日"}, item["id"])
        entry = next(e for e in actionable(host)["waiting_items"] if e["item_id"] == item["id"])
        assert entry["question"] == "入职日期写 1 月 5 日还是 1 月 12 日？"
        host.terminals._record_prompt(secretary_terminal(), "随便聊一句", host_typed=False)
        assert pending(host)[asked["decision_id"]] == "pending"      # an unrelated message doesn't answer it
        host.terminals._record_prompt(secretary_terminal(), chat_prefix("入职日期写 1 月 5 日还是 1 月 12 日？", "zh") + "写 1 月 5 日", host_typed=False)
        assert pending(host)[asked["decision_id"]] == "resolved"
        assert not any(e["item_id"] == item["id"] for e in actionable(host)["waiting_items"])
        with host.store.transaction() as db:
            answer = db.execute("SELECT answer_json FROM decisions WHERE decision_id=?", (asked["decision_id"],)).fetchone()[0]
            undelivered = db.execute("SELECT count(*) FROM inbox_events WHERE kind='user.decision.resolved' AND state!='processed'").fetchone()[0]
        assert "写 1 月 5 日" in answer and undelivered == 0           # the secretary already has it: it was typed to it
    finally:
        host.terminals.terminals.clear(); host.store.close()


def test_the_english_prefill_and_a_long_question_also_match(case):
    host, item, ident, sec, worker, terminal = fixture(case)
    try:
        question = "Which of these " + "very " * 30 + "long options?"
        asked = host._item_decision(sec, question, {}, item["id"])
        host.terminals._record_prompt(secretary_terminal(), chat_prefix(question, "en") + "the first", host_typed=False)
        assert pending(host)[asked["decision_id"]] == "resolved"
    finally:
        host.terminals.terminals.clear(); host.store.close()


def test_a_delete_confirmation_is_never_answered_from_the_chat(case):
    host, item, ident, sec, worker, terminal = fixture(case)
    try:
        ref = Inbox(host.store).receive_user_message("删掉 Work", USER)
        asked = request_delete(host, item["id"], [ref])
        question = "彻底删除「Work」？"
        host.terminals._record_prompt(secretary_terminal(), chat_prefix(question, "zh") + "删吧", host_typed=False)
        assert pending(host)[asked["decision_id"]] == "pending"
        assert "question" not in next(e for e in actionable(host)["waiting_items"] if e["item_id"] == item["id"])
    finally:
        host.terminals.terminals.clear(); host.store.close()


def test_the_question_card_has_no_reply_box_and_opens_the_chat():
    source = (WEB / "secretary.js").read_text()
    cards = source.split("  function renderDecisionForms(", 1)[1].split("\n  }\n", 1)[0]
    assert "textarea" not in cards and "回复秘书" not in cards and "发送回复" not in cards
    assert "answerInChat(" in cards
    waiting = source.split("  function renderWaitingItems(", 1)[1].split("\n  }\n", 1)[0]
    assert "item.question" in waiting and "answerInChat(" in waiting
    helper = source.split("  function chatPrefix(", 1)[1].split("\n  }\n", 1)[0]
    assert "回答「{question}」：" in helper and "60" in helper
    strings = (WEB / "strings.js").read_text()
    assert '"回答「{question}」：": "Re “{question}”: "' in strings


def codex_without_hooks():
    """A secretary terminal on Codex before its hooks are confirmed: the Host only sees what is typed into it."""
    import os
    reader, master = os.pipe()
    terminal = SimpleNamespace(key="secretary", role="secretary", tool="codex", codex_hooks=False, master=master, typed="",
                               injected=[], host_delivery_id=None, awaiting_trust=False, awaiting_login=False, idle=True,
                               user_draft_pending=False, waiting_on_user=False, ended_early=False, prompted=False,
                               last_user_input=0, last_activity=0, user_engaged=False, process=None)
    return terminal, reader


def typed_into_codex(case, *keys):
    """Ask a question, type the keys the way the window sends them, and return the question's state."""
    import os
    host, item, ident, sec, worker, _ = fixture(case)
    terminal, reader = codex_without_hooks()
    try:
        asked = host._item_decision(sec, "先投哪个平台？", {}, item["id"])
        host.terminals.terminals["secretary"] = terminal
        for data in keys:
            host.terminals.write(USER, "secretary", data)
            os.read(reader, 65536)
        return pending(host)[asked["decision_id"]]
    finally:
        host.terminals.terminals.clear(); host.store.close(); os.close(terminal.master); os.close(reader)


PREFILL = b"\x1b[200~" + "回答「先投哪个平台？」：".encode() + b"\x1b[201~"


def test_codex_without_hooks_also_closes_the_question(case):
    assert typed_into_codex(case, PREFILL, "先投 SSRN".encode(), b"\r") == "resolved"


def test_codex_without_hooks_closes_it_after_a_long_answer(case):
    assert typed_into_codex(case, PREFILL, ("因为收录更快，" * 60).encode(), b"\r") == "resolved"


def test_codex_without_hooks_keeps_it_when_the_prefill_was_cleared(case):
    assert typed_into_codex(case, PREFILL, b"\x15", "先聊别的".encode(), b"\r") == "pending"


def test_codex_without_hooks_keeps_it_when_the_prefill_was_deleted(case):
    assert typed_into_codex(case, PREFILL, b"\x7f" * 20, "先聊别的".encode(), b"\r") == "pending"


def test_the_prefill_added_after_an_unsent_draft_still_answers(case):
    assert typed_into_codex(case, "顺便说一下 ".encode(), PREFILL, "先投 SSRN".encode(), b"\r") == "resolved"


# ---- answered in the user's own words: the secretary closes the card --------------------------------------------

def say(host, text):
    """The user types to the secretary; returns the ID of their message."""
    host.terminals._record_prompt(secretary_terminal(), text, host_typed=False)
    with host.store.transaction() as db:
        return db.execute("SELECT event_id FROM inbox_events WHERE kind='user.typed' ORDER BY rowid DESC LIMIT 1").fetchone()[0]


def test_the_secretary_closes_a_question_the_user_answered_in_their_own_words(case):
    host, item, ident, sec, worker, terminal = fixture(case)
    try:
        asked = host._item_decision(sec, "先投哪个平台？", {}, item["id"])["decision_id"]
        case.clock.advance(5)
        said = say(host, "平台就 SSRN 吧")
        assert pending(host)[asked] == "pending"
        closed = host.handlers()["close_question"](sec, asked, "先投 SSRN", [said])
        assert closed["closed"] and "asked_by_execution" not in closed
        assert pending(host)[asked] == "resolved"
        with host.store.transaction() as db:
            answer = db.execute("SELECT answer_json FROM decisions WHERE decision_id=?", (asked,)).fetchone()[0]
            undelivered = db.execute("SELECT count(*) FROM inbox_events WHERE kind='user.decision.resolved' AND state!='processed'").fetchone()[0]
        assert "平台就 SSRN 吧" in answer and said in answer and undelivered == 0   # the user's words are kept with it
    finally:
        host.terminals.terminals.clear(); host.store.close()


def test_reading_the_users_message_shows_the_questions_still_open(case):
    """Tried for real 2026-12-15: told "先投 SSRN 吧", the secretary updated the item, citing the message, and never
    closed the card: nothing in front of it said the question was still on the home page."""
    host, item, ident, sec, worker, terminal = fixture(case)
    try:
        say(host, "帮我看看投哪里")
        case.clock.advance(5)
        read = host.handlers()["read_input"]
        assert "still_open" not in read(sec, "latest")
        asked = host._item_decision(sec, "先投哪个平台？", {}, item["id"])["decision_id"]
        assert "still_open" not in read(sec, "latest")                 # said before it was asked: no answer to it
        case.clock.advance(5)
        said = say(host, "平台就 SSRN 吧")
        shown = read(sec, "latest")["still_open"]
        assert shown["questions"] == [{"decision_id": asked, "question": "先投哪个平台？"}] and "close_question" in shown["note"]
        host.handlers()["close_question"](sec, asked, "SSRN", [said])
        assert "still_open" not in read(sec, "latest")
    finally:
        host.terminals.terminals.clear(); host.store.close()


def test_the_secretary_cannot_close_a_question_without_an_answer_from_the_user(case):
    host, item, ident, sec, worker, terminal = fixture(case)
    try:
        before = say(host, "帮我看看投哪里")
        case.clock.advance(5)
        asked = host._item_decision(sec, "先投哪个平台？", {}, item["id"])["decision_id"]
        close = host.handlers()["close_question"]
        for refs in ([], ["made-up"], [before]):      # nothing, not a message, said before the question was asked
            with pytest.raises(PermissionError):
                close(sec, asked, "SSRN", refs)
        assert pending(host)[asked] == "pending"
    finally:
        host.terminals.terminals.clear(); host.store.close()


def test_the_secretary_cannot_close_a_delete_confirmation(case):
    host, item, ident, sec, worker, terminal = fixture(case)
    try:
        asked = request_delete(host, item["id"], [say(host, "删掉 Work")])["decision_id"]
        case.clock.advance(5)
        with pytest.raises(PermissionError):
            host.handlers()["close_question"](sec, asked, "删", [say(host, "对，删吧")])
        assert pending(host)[asked] == "pending"
    finally:
        host.terminals.terminals.clear(); host.store.close()


def test_closing_an_executors_question_says_who_to_tell(case):
    host, item, ident, sec, worker, terminal = fixture(case)
    try:
        asked = host._item_decision(worker, "用哪个模板？", {})["decision_id"]
        case.clock.advance(5)
        assert next(d for d in host._secretary_overview(sec)["decisions"] if d["decision_id"] == asked)["asked_by_execution"] == ident
        assert host.handlers()["close_question"](sec, asked, "第二个", [say(host, "用第二个")])["asked_by_execution"] == ident
    finally:
        host.terminals.terminals.clear(); host.store.close()


def test_only_the_secretary_has_the_tool():
    from attention.goals.secretary import EXECUTION_ACTIONS, SECRETARY_ACTIONS
    assert "close_question" in SECRETARY_ACTIONS and "close_question" not in EXECUTION_ACTIONS
    assert "close_question" in (ROOT / "src/attention/resources/secretary.md").read_text()


def test_a_failed_run_question_is_answered_from_the_chat_too(case):
    """The Host asks this one itself, so it has no secretary_decisions row; it used to stay open after the answer."""
    host, item, ident, sec, worker, terminal = fixture(case)
    try:
        question = "执行未完成，是否重试或调整任务？"
        first = host.decisions.create("__office__", question, {"kind": "run_failure", "run_id": "a", "input_event_ids": []})
        second = host.decisions.create("__office__", question, {"kind": "run_failure", "run_id": "b", "input_event_ids": []})
        host.terminals._record_prompt(secretary_terminal(), chat_prefix(question, "zh") + "重试", host_typed=False)
        assert pending(host) == {first: "resolved", second: "pending"}      # one answer, one card
    finally:
        host.terminals.terminals.clear(); host.store.close()


def test_codex_without_hooks_keeps_the_users_words(case):
    """Without them the secretary could never cite what the user said."""
    import os
    host, item, ident, sec, worker, _ = fixture(case)
    terminal, reader = codex_without_hooks()
    try:
        host.terminals.terminals["secretary"] = terminal
        for data in ("先投 OSF".encode(), b"\x7f\x7f\x7f", b"SSRN", b"\r"):
            host.terminals.write(USER, "secretary", data); os.read(reader, 65536)
        assert host._read_input(sec, "latest")["text"] == "先投 SSRN"
    finally:
        host.terminals.terminals.clear(); host.store.close(); os.close(terminal.master); os.close(reader)


def test_an_executors_question_closed_by_the_host_still_shows_who_to_tell(case):
    host, item, ident, sec, worker, terminal = fixture(case)
    try:
        host._item_decision(worker, "用哪个模板？", {})
        say(host, chat_prefix("用哪个模板？", "zh") + "第二个")
        overview = host._secretary_overview(sec)
        assert overview["decisions"] == []
        assert overview["answered_executor_questions"] == [{"question": "用哪个模板？", "answer": "第二个", "asked_by_execution": ident}]
    finally:
        host.terminals.terminals.clear(); host.store.close()
