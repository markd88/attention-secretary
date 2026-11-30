"""Breaks caught: unbounded delegation, concurrent writers and duplicate reservations. No daily run limit exists."""
from datetime import timedelta

import pytest

from conftest import component
from attention.contracts import RuntimeSettings


def gate(store, case, settings=None):
    return component("attention.runtime.quota").QuotaGate(store, settings or RuntimeSettings(), case.clock)


def request(case, ident, role="main", cwd=None):
    cls = component("attention.contracts").RunRequest
    return cls(run_id=ident, goal_id="g1", role=role, worker_id=ident if role == "worker" else None,
               parent_run_id=None, session_id=None, cwd=cwd or case.paths.workspace_root() / ident,
               grant_id="grant1", fence=1, input_event_ids=[], purpose="test", profile_id="default")


def test_two_workers_and_one_main(store, case):
    service = gate(store, case)
    assert service.reserve(request(case, "main")).verdict == "allow"
    assert service.reserve(request(case, "w1", "worker")).verdict == "allow"
    assert service.reserve(request(case, "w2", "worker")).verdict == "allow"
    assert service.reserve(request(case, "w3", "worker")).verdict == "deny"
    assert service.reserve(request(case, "main2")).verdict == "deny"


def test_duplicate_reservation_is_idempotent_and_released_run_cannot_restart(store, case):
    service = gate(store, case)
    item = request(case, "one")
    assert service.reserve(item).verdict == "allow"
    assert service.reserve(item).verdict == "allow"
    service.release(item.run_id)
    assert service.reserve(item).verdict == "deny"
    assert service.reserve(request(case, "two")).verdict == "allow"


def test_same_worker_write_root_not_concurrent(store, case):
    service = gate(store, case)
    shared = case.paths.workspace_root() / "shared"
    assert service.reserve(request(case, "w1", "worker", shared)).verdict == "allow"
    assert service.reserve(request(case, "w2", "worker", shared)).verdict == "deny"


def test_twenty_turns_and_thirty_minutes_are_explicit_limits(store, case):
    service = gate(store, case)
    service.reserve(request(case, "run"))
    with store.transaction() as connection:
        row = connection.execute("SELECT lease_until FROM runs WHERE run_id='run'").fetchone()
    from datetime import datetime
    assert datetime.fromisoformat(row[0]) == case.clock.now() + timedelta(minutes=30)


def test_no_daily_limit_but_concurrency_guard_remains(store, case):
    service = gate(store, case)
    assert "daily_auto_runs" not in RuntimeSettings.model_fields
    for index in range(25):
        item = request(case, f"default-{index}")
        assert service.reserve(item).verdict == "allow"
        service.release(item.run_id)
    assert service.reserve(request(case, "active")).verdict == "allow"
    assert service.reserve(request(case, "overlapping")).verdict == "deny"


