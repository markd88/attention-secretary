"""Synthetic retention pressure must not erase recovery or retry identities."""
import asyncio
from datetime import timedelta
import hashlib
import json
from types import SimpleNamespace

import pytest

from attention.daemon import build_host, step
from attention.contracts import RuntimeSettings
from attention.progress_requests import PREFIX
from attention.runtime.store import encode
from test_progress_requests import fixture


@pytest.fixture
def office(case):
    host, item, ident, secretary, worker, terminal = fixture(case)
    yield host, item, ident, secretary, worker, terminal
    host.terminals.terminals.clear()
    host.store.close()


def insert_request(office, key, *, state="cancelled", days=40, **fields):
    host, item, ident, _, _, _ = office
    created = host.clock.now() - timedelta(days=days)
    body = {
        "request_id": key, "request_key": key, "execution_id": ident,
        "item_id": item["id"], "run_id": "worker-run", "fence": 1,
        "purpose": "Synthetic progress detail " + "x" * 800, "state": state,
        "created_at": created.isoformat(),
        "expires_at": (created + timedelta(minutes=10)).isoformat(),
        "authority": "internal_progress_only", **fields,
    }
    with host.store.transaction() as db:
        db.execute("INSERT INTO settings VALUES (?,?)", (PREFIX + key, encode(body)))
    return body


def stored(host, key):
    with host.store.transaction() as db:
        row = db.execute("SELECT value_json FROM settings WHERE key=?", (PREFIX + key,)).fetchone()
    return json.loads(row[0])


def test_old_details_compact_but_retry_identity_survives_full_host_restart(office, case):
    host, _, ident, secretary, _, terminal = office
    body = insert_request(office, "old-key")
    assert host.progress_requests.compact() == 1
    receipt = stored(host, "old-key")
    assert "purpose" not in receipt
    assert receipt["detail_compacted"] is True
    assert receipt["purpose_sha256"] == hashlib.sha256(body["purpose"].encode()).hexdigest()
    assert {k: receipt[k] for k in body if k != "purpose"} == {
        k: v for k, v in body.items() if k != "purpose"
    }
    host.store.close()
    reopened = build_host(case.paths, RuntimeSettings())
    reopened.clock = reopened.store.clock = case.clock
    reopened.terminals.get = lambda key: terminal
    try:
        same = reopened.progress_requests.ask(secretary, ident, body["purpose"], "old-key")
        assert same["request_id"] == "old-key" and same["state"] == "cancelled"
        with pytest.raises(ValueError, match="conflicts"):
            reopened.progress_requests.ask(secretary, ident, "Changed purpose", "old-key")
        assert reopened.progress_requests.compact() == 0
        assert list(reopened.progress_requests._pending()) == []
        assert reopened.progress_requests.list(ident)[0]["detail_compacted"] is True
        assert stored(reopened, "old-key") == receipt
    finally:
        reopened.store.close()


def test_capacity_pressure_is_batched_and_preserves_newest_details(office):
    host = office[0]
    for number in range(1205):
        insert_request(office, f"capacity-{number}", days=2)
    sizes = [host.progress_requests.compact() for _ in range(14)]
    assert max(sizes) <= 100 and sum(sizes) == 205
    assert stored(host, "capacity-0")["detail_compacted"]
    assert stored(host, "capacity-204")["detail_compacted"]
    assert "purpose" in stored(host, "capacity-205")
    assert "purpose" in stored(host, "capacity-1204")
    with host.store.transaction() as db:
        assert db.execute("SELECT COUNT(*) FROM settings WHERE key GLOB 'progress_request:*'").fetchone()[0] == 1205


def test_protected_first_page_does_not_starve_later_eligible_requests(office):
    host = office[0]
    for number in range(105):
        insert_request(office, f"unknown-{number}", state="unconfirmed")
    insert_request(office, "eligible")
    assert host.progress_requests.compact() == 0
    assert host.progress_requests.compact() == 1
    assert "purpose" in stored(host, "unknown-0")
    assert stored(host, "eligible")["detail_compacted"]


@pytest.mark.parametrize("state", ["queued", "sending", "awaiting_reply", "unconfirmed", "unknown"])
def test_unresolved_requests_never_lose_details(office, state):
    host = office[0]
    body = insert_request(office, "protected", state=state)
    insert_request(office, "eligible")
    assert host.progress_requests.compact() == 1
    assert stored(host, "protected") == body


@pytest.mark.parametrize("protection", ["delivery", "pending_event", "claimed_event", "missing_report"])
def test_recovery_evidence_precedes_age_or_capacity(office, protection):
    host, _, ident, _, _, _ = office
    fields = {"state": "replied", "report_id": "missing",
              "replied_at": (host.clock.now() - timedelta(days=40)).isoformat()} if protection == "missing_report" else {}
    body = insert_request(office, "protected", **fields)
    with host.store.transaction() as db:
        if protection == "delivery":
            db.execute("INSERT INTO settings VALUES (?,?)", (
                "terminal_delivery:retention",
                encode({"run_id": "worker-run", "phase": "uncertain"}),
            ))
        elif protection.endswith("event"):
            from factories import new_event
            from attention.contracts import ActorContext
            event = new_event("execution.progress", payload={"execution_id": ident})
            host.store.ingest(event, ActorContext(kind="host", actor_id="fixture"))
            if protection == "claimed_event":
                host.store.claim([event.event_id], "sec-run")
    assert host.progress_requests.compact() == 0
    assert stored(host, "protected") == body


def test_replied_detail_waits_for_secretary_consumption_and_keeps_report(office, case):
    host, _, ident, secretary, worker, _ = office
    request = host.progress_requests.ask(secretary, ident, "Synthetic progress?", "reply")

    async def inject(key, line, note, **more):
        pass

    host.terminals.inject = inject
    asyncio.run(host.progress_requests.deliver())
    result = host.progress_requests.reply(worker, request["request_id"], "milestone", "Synthetic result")
    case.clock.advance(31 * 86400)
    assert host.progress_requests.compact() == 0
    event = next(e for e in host.store.pending() if e.payload.get("report_id") == result["report_id"])
    host.store.claim([event.event_id], "sec-run")
    assert host.progress_requests.compact() == 0
    host.store.finish_events([event.event_id], "sec-run")
    assert host.progress_requests.compact() == 1
    receipt = stored(host, request["request_id"])
    assert receipt["report_id"] == result["report_id"]
    assert host.executions.reports(ident)[0]["summary"] == "Synthetic result"
    with pytest.raises(ValueError, match="awaiting"):
        host.progress_requests.reply(worker, request["request_id"], "milestone", "Late replay")


def test_recent_expiry_and_clock_skew_stay_outside_pressure_cleanup(office, monkeypatch):
    import attention.progress_requests as module
    host = office[0]
    monkeypatch.setattr(module, "DETAIL_LIMIT", 1)
    recent = insert_request(office, "recent", days=0.01)
    future = insert_request(office, "future", expires_at=(host.clock.now() + timedelta(days=1)).isoformat())
    naive = insert_request(office, "naive", created_at="2020-01-01T00:00:00")
    insert_request(office, "old")
    assert host.progress_requests.compact() == 1
    for body in (recent, future, naive):
        assert stored(host, body["request_id"]) == body


def test_capacity_cleanup_cannot_reset_hourly_rate_limit(office, monkeypatch):
    import attention.progress_requests as module
    host, _, ident, secretary, _, _ = office
    monkeypatch.setattr(module, "DETAIL_LIMIT", 1)
    for number in range(2):
        insert_request(office, f"recent-{number}", days=0.01)
    assert host.progress_requests.compact() == 0
    assert host.progress_requests.ask(secretary, ident, "Another question", "another") == {"status": "rate_limited"}


def test_malformed_or_foreign_rows_do_not_block_later_eligible_requests(office):
    host = office[0]
    with host.store.transaction() as db:
        db.execute("INSERT INTO settings VALUES (?,?)", (PREFIX + "broken", "{broken"))
        db.execute("INSERT INTO settings VALUES (?,?)", ("progressXrequest:foreign", encode({"purpose": "Keep"})))
    insert_request(office, "invalid", purpose=123)
    insert_request(office, "old")
    assert host.progress_requests.compact() == 1
    assert stored(host, "invalid")["purpose"] == 123
    with host.store.transaction() as db:
        assert db.execute("SELECT value_json FROM settings WHERE key=?", (PREFIX + "broken",)).fetchone()[0] == "{broken"
        assert json.loads(db.execute("SELECT value_json FROM settings WHERE key='progressXrequest:foreign'").fetchone()[0]) == {"purpose": "Keep"}


def test_maintenance_failure_rolls_back_and_retries_without_affecting_secretary(office, case):
    host = office[0]
    bodies = [insert_request(office, key) for key in ("first", "second")]
    with host.store.transaction() as db:
        db.execute("CREATE TRIGGER fail_compaction BEFORE UPDATE ON settings "
                   "WHEN NEW.key='progress_request:second' BEGIN SELECT RAISE(ABORT,'synthetic failure'); END")
    assert host.progress_requests.maintain() == 0
    assert [stored(host, body["request_id"]) for body in bodies] == bodies
    with host.store.transaction() as db:
        db.execute("DROP TRIGGER fail_compaction")
    assert host.progress_requests.maintain() == 0
    case.clock.advance(61)
    assert host.progress_requests.maintain() == 2


def test_offline_loop_maintains_requests_but_explicit_stop_does_not(office, case):
    host = office[0]
    host.terminals.terminals.clear()
    with host.store.transaction() as db:
        db.execute("UPDATE runs SET state='succeeded'")
    insert_request(office, "old")
    app = SimpleNamespace(state=SimpleNamespace(model_execution_enabled=False))
    asyncio.run(step(host, app))
    assert stored(host, "old")["detail_compacted"]
    assert host.terminals.terminals == {}
    insert_request(office, "stopped")
    with host.store.transaction() as db:
        db.execute("INSERT INTO settings VALUES ('background_user_stopped',?)", (encode({"stopped": True}),))
    case.clock.advance(61)
    asyncio.run(step(host, app))
    assert "purpose" in stored(host, "stopped")


def test_secretary_loop_maintains_requests_without_starting_model(office, monkeypatch):
    host = office[0]
    host.terminals.terminals.clear()
    with host.store.transaction() as db:
        db.execute("UPDATE runs SET state='succeeded'")
        db.execute("UPDATE inbox_events SET state='processed'")
    insert_request(office, "old")
    calls = []

    async def advance(events):
        calls.append(events)
        return {"started": []}

    monkeypatch.setattr(host, "_advance", advance)
    assert asyncio.run(host.tick()) == {"started": []}
    assert len(calls) == 1 and stored(host, "old")["detail_compacted"]
