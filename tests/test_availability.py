"""The offline badge needs solid, fresh evidence: a false 「网络不可用」 reads as Attention being broken (2026-12-10)."""
from datetime import datetime, timedelta, timezone

from attention.runtime.availability import Availability


class Clock:
    def __init__(self):
        self.wall = datetime(2026, 12, 10, 18, 0, tzinfo=timezone.utc)
        self.awake = 1000.0          # like time.monotonic on a Mac: does not advance while asleep

    def now(self):
        return self.wall

    def run(self, seconds):          # awake time passes
        self.wall += timedelta(seconds=seconds); self.awake += seconds

    def sleep(self, seconds):        # the Mac sleeps: only the wall clock moves
        self.wall += timedelta(seconds=seconds)


def checker(results):
    clock, calls = Clock(), []
    def probe(target):
        calls.append(clock.wall)
        return results.pop(0) if results else True
    availability = Availability(clock, probe=probe, monotonic=lambda: clock.awake)
    return availability, clock, calls


def drive(availability, clock, seconds, step=1):
    for _ in range(int(seconds / step)):
        availability.check_network(None)
        clock.run(step)


def test_one_failed_check_does_not_show_offline():
    availability, clock, calls = checker([False])
    availability.check_network(None)
    assert availability.network_ok is False               # the loop still waits for the network
    assert availability.state()["online"] is True          # but the badge doesn't claim it's down yet


def test_offline_shows_only_after_failing_for_a_while():
    availability, clock, calls = checker([False] * 50)
    drive(availability, clock, 50)
    assert availability.state()["online"] is True
    drive(availability, clock, 40)
    assert availability.state() == {**availability.state(), "online": False, "reason": "network"}


def test_waking_from_sleep_rechecks_at_once_and_clears_the_badge():
    availability, clock, calls = checker([False] * 30)
    drive(availability, clock, 600)                         # down long enough to show, backoff grown
    assert availability.state()["reason"] == "network"
    clock.sleep(3600)
    availability.probe = lambda target: (calls.append(clock.wall), True)[1]
    before = len(calls)
    assert availability.check_network(None) is True         # probed right away, not at the old backoff
    assert len(calls) == before + 1 and availability.state()["online"] is True


def test_after_waking_a_failed_check_starts_the_count_over():
    availability, clock, calls = checker([False] * 100)
    drive(availability, clock, 600)
    clock.sleep(3600)
    availability.check_network(None)
    assert availability.state()["online"] is True           # fresh evidence needed after sleep


def test_a_secretary_turn_that_answered_proves_the_network_works():
    availability, clock, calls = checker([False] * 100)
    drive(availability, clock, 600)
    assert availability.state()["reason"] == "network"
    availability.record_reachable()
    assert availability.network_ok is True and availability.state()["online"] is True


def test_the_host_hands_out_work_on_the_raw_check_not_the_patient_badge():
    availability, clock, calls = checker([False])
    availability.check_network(None)
    assert availability.can_work() is False and availability.state()["online"] is True


def test_woke_is_reported_once_per_sleep():
    availability, clock, calls = checker([])
    assert availability.woke() is False
    clock.run(5)
    assert availability.woke() is False
    clock.sleep(600)
    assert availability.woke() is True and availability.woke() is False
