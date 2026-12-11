"""Offline means offline: no network or no model, the Host refuses new messages and says why."""
import asyncio
from datetime import timedelta
import json
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from attention.api.routes import create_app
from attention.contracts import ActorContext, ConnectionProfile, RuntimeEvent, RuntimeSettings
from attention.daemon import SystemClock, build_host, step
from attention.runtime.inbox import Inbox


class Later(SystemClock):
    def __init__(self):
        self.offset = timedelta()

    def now(self):
        return super().now() + self.offset


class Model:
    processes = {}
    profile = ConnectionProfile(profile_id="selected", cli_path=Path("/usr/bin/true"), model="test",
                                host_env={"ANTHROPIC_BASE_URL": "https://models.example:8443"})

    def __init__(self, host, answer=True):
        self.host, self.answer, self.calls = host, answer, 0

    async def run(self, request, context):
        self.calls += 1
        if self.answer:
            yield RuntimeEvent(event_id=str(uuid4()), source="agent", source_key=request.run_id + ":0", kind="agent.message",
                               goal_id=request.goal_id, run_id=request.run_id, sequence=0,
                               payload={"message": {"content": [{"type": "text", "text": "ok"}]}, "fence": context.fence},
                               created_at=self.host.clock.now())
        yield RuntimeEvent(event_id=str(uuid4()), source="agent", source_key=request.run_id + ":final", kind="run.finished",
                           goal_id=request.goal_id, run_id=request.run_id, sequence=1,
                           payload={"status": "success" if self.answer else "failed", "session_id": None,
                                    "result": "ok" if self.answer else "", "fence": context.fence},
                           created_at=self.host.clock.now())

    async def stop(self, run_id):
        pass


@pytest.fixture
def office(case):
    host = build_host(case.paths, RuntimeSettings())
    clock = Later()
    host.clock = host.timers.clock = host.supervisor.clock = host.supervisor.quota.clock = host.availability.clock = clock
    model = Model(host)
    host.adapter = host.supervisor.adapter = model
    probes = []
    host.availability.probe = lambda target: probes.append(target) or host.availability_reachable
    host.availability_reachable = True
    app = create_app(host, case.paths, RuntimeSettings())
    app.state.model_execution_enabled = True
    app.state.auth.bind_origin("http://127.0.0.1:8765")
    client = TestClient(app, base_url="http://127.0.0.1:8765")
    client.headers.update({"Authorization": "Bearer " + app.state.auth.ui_token, "Origin": "http://127.0.0.1:8765"})
    yield host, app, client, clock, model, probes
    host.store.close()


def availability(client):
    """The Host's own online/offline verdict, as the diagnostic log records it (the window no longer shows it)."""
    app = client.app
    return app.state.host.availability.state(app.state.host.adapter.profile is not None,
                                             bool(app.state.model_execution_enabled))


def queue_message(host, text="hello"):
    Inbox(host.store).receive_user_message(text, ActorContext(kind="user", actor_id="ui"), None, str(uuid4()))


def test_unconfigured_or_disabled_model_is_offline(office):
    host, app, client, clock, model, probes = office
    app.state.model_execution_enabled = False
    state = availability(client)
    assert state["online"] is False and state["reason"] == "disabled"
    host.adapter.profile = None
    assert availability(client)["reason"] == "unconfigured"


def test_network_loss_is_offline_and_status_says_why(office):
    host, app, client, clock, model, probes = office
    awake = [1000.0]
    host.availability.monotonic = lambda: awake[0]
    def run(seconds):
        awake[0] += seconds
        clock.offset += timedelta(seconds=seconds)
    host.availability_reachable = False
    asyncio.run(step(host, app))
    assert probes == [("models.example", 8443)]
    assert host.availability.can_work() is False                 # no work handed out meanwhile
    assert availability(client)["online"] is True                # one failed check is not enough to say so
    run(61)
    asyncio.run(step(host, app))
    state = availability(client)
    assert state["online"] is False and state["reason"] == "network"
    host.availability_reachable = True
    run(600)
    asyncio.run(step(host, app))
    assert availability(client)["online"] is True


def test_model_failure_backs_off_then_reopens(office):
    host, app, client, clock, model, probes = office
    model.answer = False
    assert availability(client)["online"] is True
    queue_message(host)

    async def drain():
        await step(host, app)
        await asyncio.gather(*host.supervisor.tasks.values())
        await step(host, app)

    asyncio.run(drain())
    first = host.availability.state()
    assert first["online"] is False and first["reason"] == "model"
    assert availability(client)["online"] is False
    clock.offset = timedelta(minutes=2)
    assert host.availability.state()["online"] is True
    host.availability.record_model_failure()
    assert host.availability.state()["reason"] == "model"
    clock.offset = timedelta(minutes=3, seconds=30)
    assert host.availability.state()["online"] is False
    host.availability.record_model_success()
    assert host.availability.state()["online"] is True


def test_offline_host_starts_no_model_runs_but_keeps_time(office):
    host, app, client, clock, model, probes = office
    from attention.inspection_schedule import ScheduleConfig
    host.inspection_schedule.configure(ScheduleConfig(mode="ordinary"))   # a timer that fires regardless of the hour
    host.availability_reachable = False
    Inbox(host.store).receive_user_message("accepted while online", ActorContext(kind="user", actor_id="ui"))
    for minutes in (31, 62, 93):
        clock.offset = timedelta(minutes=minutes)
        asyncio.run(step(host, app))
    assert model.calls == 0
    with host.store.transaction() as connection:
        due = connection.execute("SELECT COUNT(*) FROM inbox_events WHERE source='timer' AND state='pending'").fetchone()[0]
    assert due == 3
    host.availability_reachable = True
    clock.offset = timedelta(minutes=100)

    async def recover():
        await step(host, app)
        await asyncio.gather(*host.supervisor.tasks.values())

    asyncio.run(recover())
    assert model.calls == 1


def test_network_probe_is_throttled(office):
    host, app, client, clock, model, probes = office
    asyncio.run(step(host, app))
    asyncio.run(step(host, app))
    assert len(probes) == 1
    clock.offset = timedelta(seconds=31)
    asyncio.run(step(host, app))
    assert len(probes) == 2
