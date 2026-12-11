"""The Host wakes the single secretary for routine checks (here on the old 30-minute timer), never twice at once."""
import asyncio
from datetime import timedelta
import json
from uuid import uuid4

import pytest

from attention.contracts import ActorContext, RuntimeEvent, RuntimeSettings
from attention.daemon import SystemClock, build_host
from attention.goals.secretary import PERIODIC_PURPOSE
from attention.runtime.inbox import Inbox


class Later(SystemClock):
    """Wall clock shifted forward, so timers can be driven without sleeping."""

    def __init__(self):
        self.offset = timedelta()

    def now(self):
        return super().now() + self.offset


class GatedModel:
    processes = {}

    def __init__(self, host):
        self.host, self.calls, self.gate = host, [], None

    async def run(self, request, context):
        self.calls.append(json.loads(request.purpose))
        if self.gate is not None:
            await self.gate.wait()
        yield RuntimeEvent(
            event_id=str(uuid4()), source="agent", source_key=request.run_id + ":final", kind="run.finished",
            goal_id=request.goal_id, run_id=request.run_id, sequence=0,
            payload={"status": "success", "session_id": "session-main", "result": "Checked", "fence": context.fence},
            created_at=self.host.clock.now(),
        )

    async def stop(self, run_id):
        pass


@pytest.fixture
def office(case):
    host = build_host(case.paths, RuntimeSettings())
    # These tests drive the wall clock forward; the old 30-minute timer keeps them independent of the time of day.
    from attention.inspection_schedule import ScheduleConfig
    host.inspection_schedule.configure(ScheduleConfig(mode="ordinary"))
    clock = Later()
    host.clock = host.timers.clock = host.supervisor.clock = host.supervisor.quota.clock = clock
    model = GatedModel(host)
    host.adapter = host.supervisor.adapter = model
    yield host, clock, model
    host.store.close()


async def settle(host, rounds=6):
    for _ in range(rounds):
        await host.tick()
        tasks = list(host.supervisor.tasks.values())
        if tasks:
            await asyncio.gather(*tasks)


def periodic_inputs(payload):
    return [event for event in payload["inputs"] if event["source"] == "timer"
            and event["payload"].get("purpose") == PERIODIC_PURPOSE]


def test_secretary_wakes_every_thirty_minutes(office):
    host, clock, model = office
    asyncio.run(settle(host))
    assert model.calls == []
    clock.offset = timedelta(minutes=31)
    asyncio.run(settle(host))
    assert len(model.calls) == 1 and len(periodic_inputs(model.calls[0])) == 1
    clock.offset = timedelta(minutes=45)
    asyncio.run(settle(host))
    assert len(model.calls) == 1
    clock.offset = timedelta(minutes=62)
    asyncio.run(settle(host))
    assert len(model.calls) == 2


def test_periodic_wake_is_skipped_while_secretary_is_running(office):
    host, clock, model = office

    async def scenario():
        model.gate = asyncio.Event()
        clock.offset = timedelta(minutes=29)
        Inbox(host.store).receive_user_message("hello", ActorContext(kind="user", actor_id="ui"))
        await host.tick()
        await asyncio.sleep(0.05)
        assert len(model.calls) == 1
        clock.offset = timedelta(minutes=31)
        await host.tick()
        await host.tick()
        await asyncio.sleep(0.05)
        model.gate.set()
        await asyncio.gather(*host.supervisor.tasks.values())
        model.gate = None
        await settle(host)

    asyncio.run(scenario())
    assert len(model.calls) == 1
    with host.store.transaction() as connection:
        assert connection.execute("SELECT COUNT(*) FROM inbox_events WHERE state IN ('pending','claimed')").fetchone()[0] == 0


def test_missed_wakes_after_downtime_collapse_into_one(office):
    host, clock, model = office
    for minutes in (31, 62, 93, 124):
        clock.offset = timedelta(minutes=minutes)
        host.timers.enqueue_due()
    asyncio.run(settle(host))
    assert len(model.calls) == 1
    assert len(periodic_inputs(model.calls[0])) == 1


def test_periodic_timer_is_registered_once_across_restarts(case):
    for _ in range(2):
        host = build_host(case.paths, RuntimeSettings())
        host.store.close()
    host = build_host(case.paths, RuntimeSettings())
    with host.store.transaction() as connection:
        rows = connection.execute("SELECT recurrence_json FROM timers WHERE dedupe_key='secretary:periodic'").fetchall()
    host.store.close()
    assert len(rows) == 1 and json.loads(rows[0][0]) == {"kind": "interval", "seconds": 1800}
