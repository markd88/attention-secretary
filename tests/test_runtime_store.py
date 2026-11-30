"""Breaks caught: dropped inputs, impersonation, conflicting retries and non-atomic claims."""
from __future__ import annotations

import sqlite3

import pytest

from conftest import component
from attention.contracts import ActorContext
from factories import new_event

USER = ActorContext(kind="user", actor_id="ui", run_id=None)


def test_source_key_deduplicates(store):
    event = new_event("user.message", source_key="m1", payload={"text": "hello"})
    first = store.ingest(event, USER)
    assert store.ingest(event, USER) == first
    assert len(store.pending()) == 1


def test_restart_preserves_pending(store, case):
    event = new_event("user.message", goal_id="g1")
    store.ingest(event, USER)
    store.close()
    reopened = component("attention.runtime.store").RuntimeStore(case.paths.database_path(), case.clock)
    reopened.migrate()
    try:
        assert reopened.pending("g1")[0].payload == event.payload
        assert reopened.pending("g1")[0].event_id == event.event_id
    finally:
        reopened.close()


def test_worker_cannot_impersonate_user(store):
    event = new_event("user.decision.resolved", run_id="r1", payload={"answer": "approve"})
    worker = ActorContext(kind="worker", actor_id="w1", run_id="r1")
    with pytest.raises(ValueError, match="identity"):
        store.ingest(event, worker)
    assert store.pending() == []


def test_worker_cannot_use_user_namespace(store):
    event = new_event("user.message", run_id="r1").model_copy(update={"source": "worker"})
    with pytest.raises(ValueError, match="identity"):
        store.ingest(event, ActorContext(kind="worker", actor_id="w1", run_id="r1"))


def test_worker_cannot_claim_another_run(store):
    event = new_event("worker.completed", run_id="r-other")
    with pytest.raises(ValueError, match="identity"):
        store.ingest(event, ActorContext(kind="worker", actor_id="w1", run_id="r1"))


def test_migration_preserves_rows(store):
    event = new_event("user.message", payload={"text": "keep"})
    store.ingest(event, USER)
    store.migrate()
    assert store.pending()[0].payload == {"text": "keep"}


def test_conflicting_retry_does_not_replace_input(store):
    store.ingest(new_event("user.message", source_key="same", payload={"text": "no"}), USER)
    with pytest.raises(ValueError):
        store.ingest(new_event("user.message", source_key="same", payload={"text": "approve"}), USER)
    assert store.pending()[0].payload == {"text": "no"}


def test_claim_is_atomic_and_owner_bound(store):
    first = new_event("user.message")
    second = new_event("user.message")
    store.ingest(first, USER)
    store.ingest(second, USER)
    with pytest.raises(ValueError):
        store.claim([first.event_id, "missing"], "run-1")
    assert len(store.pending()) == 2
    store.claim([first.event_id], "run-1")
    with pytest.raises(ValueError):
        store.finish_events([first.event_id], "run-2")
    store.finish_events([first.event_id], "run-1")
    assert [e.event_id for e in store.pending()] == [second.event_id]


def test_checkpoint_is_detached_and_durable(store, case):
    checkpoint = {"completed": ["sources"], "remaining": ["report"], "fence": 1}
    store.put_checkpoint("g1", checkpoint)
    checkpoint["remaining"].append("unexpected")
    store.close()
    reopened = component("attention.runtime.store").RuntimeStore(case.paths.database_path(), case.clock)
    reopened.migrate()
    try:
        assert reopened.get_checkpoint("g1")["remaining"] == ["report"]
    finally:
        reopened.close()


def test_unknown_database_version_is_not_replaced(tmp_path, case):
    database = tmp_path / "newer.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute("create table marker (value text)")
        connection.execute("insert into marker values ('keep')")
        connection.execute("pragma user_version=99")
    runtime = component("attention.runtime.store").RuntimeStore(database, case.clock)
    with pytest.raises(ValueError, match="version"):
        runtime.migrate()
    runtime.close()
    with sqlite3.connect(database) as connection:
        assert connection.execute("select value from marker").fetchone()[0] == "keep"
        assert connection.execute("pragma user_version").fetchone()[0] == 99


def test_invalid_database_is_not_reset(tmp_path, case):
    database = tmp_path / "invalid.sqlite3"
    database.write_bytes(b"not a database")
    runtime = component("attention.runtime.store").RuntimeStore(database, case.clock)
    with pytest.raises(ValueError):
        runtime.migrate()
    runtime.close()
    assert database.read_bytes() == b"not a database"


def test_nested_transaction_preserves_outer_atomicity(store):
    with pytest.raises(RuntimeError):
        with store.transaction():
            store.ingest(new_event("user.message"), USER)
            raise RuntimeError("outer failed")
    assert store.pending() == []


def test_checkpoint_rejects_non_finite_payload(store):
    with pytest.raises(ValueError):
        store.put_checkpoint("g1", {"progress": float("nan")})
    assert store.get_checkpoint("g1") is None


def test_registered_worker_identity_can_deliver_only_its_goal(store):
    with store.transaction() as connection:
        connection.execute("INSERT INTO runs(run_id,goal_id,role,worker_id,grant_id,fence,state) "
                           "VALUES ('r1','g1','worker','w1','grant1',1,'running')")
    worker = ActorContext(kind="worker", actor_id="w1", run_id="r1")
    event = new_event("worker.progress", goal_id="g1", run_id="r1", sequence=1)
    store.ingest(event, worker)
    assert store.pending("g1")[0].event_id == event.event_id
    with pytest.raises(ValueError, match="identity"):
        store.ingest(new_event("worker.progress", goal_id="g-other", run_id="r1", sequence=2), worker)


def test_foreign_sqlite_file_is_not_adopted(tmp_path, case):
    database = tmp_path / "foreign.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute("create table someone_else (id integer)")
    runtime = component("attention.runtime.store").RuntimeStore(database, case.clock)
    with pytest.raises(ValueError, match="unrecognized"):
        runtime.migrate()
    runtime.close()
    with sqlite3.connect(database) as connection:
        tables = {r[0] for r in connection.execute("select name from sqlite_master where type='table'")}
    assert tables == {"someone_else"}


def test_nested_failure_preserves_successful_outer_work(store):
    first = new_event("user.message", payload={"text": "keep"})
    second = new_event("user.message", payload={"text": "rollback"})
    with store.transaction():
        store.ingest(first, USER)
        with pytest.raises(RuntimeError, match="inner"):
            with store.transaction():
                store.ingest(second, USER)
                raise RuntimeError("inner operation failed")
        store.put_checkpoint("g1", {"stage": "ready"})
    assert [event.event_id for event in store.pending()] == [first.event_id]
    assert store.get_checkpoint("g1") == {"stage": "ready"}


def test_retry_with_reordered_payload_returns_original_receipt(store):
    original = new_event(
        "user.message", source_key="retry", payload={"text": "hello", "channel": "mac"}
    )
    store.ingest(original, USER)
    retried = new_event(
        "user.message", source_key="retry", payload={"channel": "mac", "text": "hello"}
    )
    assert store.ingest(retried, USER) == original.event_id
    assert len(store.pending()) == 1


def test_finish_batch_rolls_back_when_one_event_has_another_owner(store):
    first, second = new_event("user.message"), new_event("user.message")
    for event in (first, second):
        store.ingest(event, USER)
    store.claim([first.event_id], "run-one")
    store.claim([second.event_id], "run-two")
    with pytest.raises(ValueError, match="owning run"):
        store.finish_events([first.event_id, second.event_id], "run-one")
    with store.transaction() as connection:
        states = {
            row["event_id"]: row["state"]
            for row in connection.execute("SELECT event_id,state FROM inbox_events")
        }
    assert states == {first.event_id: "claimed", second.event_id: "claimed"}


def test_duplicate_claim_is_idempotent_and_cannot_be_stolen(store):
    event = new_event("user.message")
    store.ingest(event, USER)
    store.claim([event.event_id, event.event_id], "run-one")
    store.claim([event.event_id], "run-one")
    with pytest.raises(ValueError, match="owned"):
        store.claim([event.event_id], "run-two")
    store.finish_events([event.event_id], "run-one")
    assert store.pending() == []


def test_reopen_preserves_claims_and_checkpoint_through_migration(store, case):
    event = new_event("user.message", payload={"text": "pending execution"})
    store.ingest(event, USER)
    store.claim([event.event_id], "owned-run")
    store.put_checkpoint("g1", {"inputs": [event.event_id], "stage": "waiting"})
    store.close()
    reopened = component("attention.runtime.store").RuntimeStore(
        case.paths.database_path(), case.clock
    )
    reopened.migrate()
    try:
        reopened.migrate()
        with reopened.transaction() as connection:
            row = connection.execute(
                "SELECT state,claimed_by FROM inbox_events WHERE event_id=?",
                (event.event_id,),
            ).fetchone()
        assert (row["state"], row["claimed_by"]) == ("claimed", "owned-run")
        assert reopened.get_checkpoint("g1") == {
            "inputs": [event.event_id], "stage": "waiting"
        }
        reopened.finish_events([event.event_id], "owned-run")
        assert reopened.pending() == []
    finally:
        reopened.close()
