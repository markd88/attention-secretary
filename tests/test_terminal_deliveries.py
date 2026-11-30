"""Delivery recovery distinguishes never-sent, unknown, submitted and completed turns."""
import json
from pathlib import Path
from types import SimpleNamespace

from attention.contracts import ActorContext
from attention.runtime.terminal_deliveries import TerminalDeliveries
from factories import new_event


def prepared(store, tmp_path):
    event = new_event("user.message", payload={"text": "do a thing"})
    store.ingest(event, ActorContext(kind="user", actor_id="ui"))
    terminal = SimpleNamespace(run_id="run-test", hook_file=tmp_path / "stop.jsonl")
    terminal.hook_file.touch(mode=0o600)
    deliveries = TerminalDeliveries(store)
    ident = deliveries.prepare(terminal, [event.event_id])
    return deliveries, terminal, ident, event.event_id


def row(store, ident):
    with store.transaction() as connection:
        return dict(connection.execute("SELECT state,claimed_by FROM inbox_events WHERE event_id=?", (ident,)).fetchone())


def test_inspection_cursor_advances_only_on_confirmed_batch_completion(store,tmp_path):
    deliveries,terminal,ident,event=prepared(store,tmp_path)
    with store.transaction() as db:db.execute("UPDATE settings SET value_json=json_set(value_json,'$.inspection_cursor',42) WHERE key=?",('terminal_delivery:'+ident,))
    assert not deliveries.complete(ident)
    with store.transaction() as db:assert db.execute("SELECT 1 FROM settings WHERE key='inspection_completed_cursor'").fetchone() is None
    deliveries.phase(ident,'submitted');assert deliveries.complete(ident)
    with store.transaction() as db:assert json.loads(db.execute("SELECT value_json FROM settings WHERE key='inspection_completed_cursor'").fetchone()[0])==42


def test_unwritten_delivery_can_requeue(store, tmp_path):
    deliveries, terminal, ident, event = prepared(store, tmp_path)
    deliveries.recover(set())
    assert row(store, event)["state"] == "pending"
    with store.transaction() as connection:
        assert connection.execute("SELECT 1 FROM decisions WHERE state='pending'").fetchone() is None


def test_stop_receipt_after_matching_submit_recovers_completed_batch(store, tmp_path):
    deliveries, terminal, ident, event = prepared(store, tmp_path)
    deliveries.phase(ident, "sending", "note-id")
    terminal.hook_file.write_text(json.dumps({"hook_event_name": "UserPromptSubmit", "attention_delivery_id": "note-id"}) + "\n" + json.dumps({"hook_event_name": "Stop"}) + "\n")
    deliveries.recover(set())
    assert row(store, event)["state"] == "processed"
    deliveries.recover(set())
    with store.transaction() as connection:
        assert connection.execute("SELECT 1 FROM decisions WHERE state='pending'").fetchone() is None


def test_large_hook_log_tail_still_recovers_confirmed_delivery(store, tmp_path):
    deliveries, terminal, ident, event = prepared(store, tmp_path)
    deliveries.phase(ident, "sending", "note-id")
    filler = (json.dumps({"hook_event_name": "Stop"}) + "\n").encode("utf-8")
    terminal.hook_file.write_bytes(filler * 90000)
    with terminal.hook_file.open("ab") as stream:
        stream.write((json.dumps({"hook_event_name": "UserPromptSubmit", "attention_delivery_id": "note-id"}) + "\n").encode("utf-8"))
        stream.write((json.dumps({"hook_event_name": "Stop"}) + "\n").encode("utf-8"))
    assert terminal.hook_file.stat().st_size > 2 * 1024 * 1024
    deliveries.recover(set())
    assert row(store, event)["state"] == "processed"
    with store.transaction() as connection:
        assert connection.execute("SELECT 1 FROM settings WHERE key=?", ("terminal_delivery:" + ident,)).fetchone() is None


def test_live_run_claim_is_not_recovered(store, tmp_path):
    deliveries, terminal, ident, event = prepared(store, tmp_path)
    deliveries.phase(ident, "sending", "note-id")
    deliveries.recover({terminal.run_id})
    assert row(store, event) == {"state": "claimed", "claimed_by": "run-test"}


def notices(store):
    with store.transaction() as connection:
        return [json.loads(r[0]) for r in connection.execute("SELECT payload_json FROM inbox_events WHERE kind='delivery.unconfirmed'")]


def no_question_for_the_user(store):
    with store.transaction() as connection:
        return connection.execute("SELECT 1 FROM decisions WHERE state='pending'").fetchone() is None


def test_an_unknown_delivery_goes_to_the_secretary_once_and_is_not_replayed(store, tmp_path):
    """Whether the secretary saw it is unknown: never type it again, never ask the user; the secretary checks its records."""
    deliveries, terminal, ident, event = prepared(store, tmp_path)
    deliveries.phase(ident, "sending", "note-id")
    deliveries.recover(set())
    deliveries.recover(set())
    assert row(store, event)["state"] == "processed"           # not replayed
    sent = notices(store)
    assert len(sent) == 1 and sent[0]["events"][0]["event_id"] == event and "do a thing" in sent[0]["events"][0]["text"]
    assert no_question_for_the_user(store)


def test_submitted_without_stop_is_checked_by_the_secretary_not_replayed(store, tmp_path):
    deliveries, terminal, ident, event = prepared(store, tmp_path)
    deliveries.phase(ident, "submitted", "note-id")
    deliveries.recover(set())
    assert row(store, event)["state"] == "processed" and len(notices(store)) == 1 and no_question_for_the_user(store)


def routine_delivery(store, tmp_path):
    event = new_event("timer.due", payload={"purpose": "Scheduled 30-minute check: review all items, deadlines."})
    store.ingest(event, ActorContext(kind="host", actor_id="timer"))
    terminal = SimpleNamespace(run_id="run-routine", hook_file=tmp_path / "routine.jsonl")
    terminal.hook_file.touch(mode=0o600)
    deliveries = TerminalDeliveries(store)
    return deliveries, deliveries.prepare(terminal, [event.event_id]), event.event_id


def test_an_unconfirmed_routine_check_is_dropped_without_asking_the_user(store, tmp_path):
    """Missing a 30-minute check is harmless (the next one comes); only messages that could act twice need the user."""
    deliveries, ident, event = routine_delivery(store, tmp_path)
    deliveries.phase(ident, "sending", "note-id")
    deliveries.recover(set())
    assert row(store, event)["state"] == "processed"
    with store.transaction() as connection:
        assert connection.execute("SELECT 1 FROM decisions WHERE state='pending'").fetchone() is None
        assert connection.execute("SELECT 1 FROM settings WHERE key=?", ("terminal_delivery:" + ident,)).fetchone() is None


def test_the_secretary_reads_the_notice_as_a_check_not_as_new_work():
    from datetime import datetime, timezone
    from attention.contracts import RuntimeEvent
    from attention.goals.secretary import _event_message
    event = RuntimeEvent(event_id="n1", source="host", source_key="unconfirmed:x", kind="delivery.unconfirmed", goal_id="__office__",
                         payload={"events": [{"event_id": "e1", "kind": "user.message", "text": "帮我订周五的会议室"}]},
                         created_at=datetime.now(timezone.utc))
    line, note = _event_message([event], datetime.now())
    assert line == "🔁 核对上次没确认的消息"
    assert "帮我订周五的会议室" in note and "处理过就跳过" in note and "不要重复对外动作" in note
