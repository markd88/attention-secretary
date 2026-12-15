"""User 2026-12-14 (#4): a question card is just the question. Clicking it opens the secretary chat with the start of
the answer filled in; the user answers there, and sending that answer closes the card."""
from pathlib import Path
from types import SimpleNamespace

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
