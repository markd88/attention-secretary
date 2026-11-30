"""Breaks caught: lost wakeups, duplicate due events and wrong wall-clock recurrence."""
from datetime import datetime, timedelta, timezone

import pytest

from conftest import component
from factories import FakeClock


def timers(store, clock):
    return component("attention.runtime.timers").TimerService(store, clock)


def test_timer_is_event_not_direct_model_call(store, case):
    service = timers(store, case.clock)
    service.schedule("g1", case.clock.now() + timedelta(minutes=5), "review", "review-1")
    assert service.enqueue_due() == []
    assert store.pending() == []


def test_wake_catches_due_once(store, case):
    service = timers(store, case.clock)
    ident = service.schedule("g1", case.clock.now() + timedelta(minutes=5), "review", "review-1")
    case.clock.advance(600)
    assert len(service.enqueue_due()) == 1
    assert service.enqueue_due() == []
    assert len(store.pending("g1")) == 1
    assert store.pending("g1")[0].payload["timer_id"] == ident


def test_timer_survives_store_reopen(store, case):
    service = timers(store, case.clock)
    service.schedule("g1", case.clock.now(), "check", "check-1")
    store.close()
    reopened = component("attention.runtime.store").RuntimeStore(case.paths.database_path(), case.clock)
    reopened.migrate()
    try:
        assert len(timers(reopened, case.clock).enqueue_due()) == 1
        assert len(reopened.pending("g1")) == 1
    finally:
        reopened.close()


def test_missed_intervals_produce_one_catchup_event(store, case):
    service = timers(store, case.clock)
    service.schedule("g1", case.clock.now(), "periodic", "periodic-1", {"kind": "interval", "seconds": 60})
    case.clock.advance(3600)
    assert len(service.enqueue_due()) == 1
    assert service.enqueue_due() == []
    with store.transaction() as connection:
        due = connection.execute("SELECT due_at FROM timers").fetchone()[0]
    assert datetime.fromisoformat(due) > case.clock.now()


def test_daily_recurrence_tracks_dst(store):
    clock = FakeClock(datetime(2026, 3, 7, 17, tzinfo=timezone.utc))
    service = timers(store, clock)
    service.schedule("g1", clock.now(), "daily", "daily-1",
                     {"kind": "daily", "time": "09:00", "timezone": "America/Los_Angeles"})
    service.enqueue_due()
    with store.transaction() as connection:
        due = connection.execute("SELECT due_at FROM timers").fetchone()[0]
    assert datetime.fromisoformat(due) == datetime(2026, 3, 8, 16, tzinfo=timezone.utc)


def test_naive_timer_time_rejected(store, case):
    with pytest.raises(ValueError):
        timers(store, case.clock).schedule("g1", datetime(2026, 11, 20), "check", "bad")


def test_timer_retry_does_not_rearm_fired_one_shot(store, case):
    service = timers(store, case.clock)
    first = service.schedule("g1", case.clock.now(), "check", "once")
    service.enqueue_due()
    assert service.schedule("g1", case.clock.now(), "check", "once") == first
    assert service.enqueue_due() == []


def test_invalid_recurrence_rejected_without_timer(store, case):
    with pytest.raises(ValueError):
        timers(store, case.clock).schedule("g1", case.clock.now(), "check", "bad", {"kind": "interval", "seconds": 0})
    with store.transaction() as connection:
        assert connection.execute("SELECT COUNT(*) FROM timers").fetchone()[0] == 0
