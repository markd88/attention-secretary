"""Breaks caught: unmanaged runs, goal completion on process exit, revoked/late writes."""
from __future__ import annotations

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from conftest import component
from attention.contracts import RunRequest, RuntimeSettings, RuntimeEvent
from test_authorization import setup_goal


class LocalAdapter:
    def __init__(self, clock, blocked=False, empty=False):
        self.clock, self.blocked, self.empty = clock, blocked, empty
        self.ready = None
        self.stopped = []
        self.processes = {}

    async def run(self, request, context):
        if self.blocked:
            self.ready = asyncio.Event()
            await self.ready.wait()
        if not self.empty:
            yield RuntimeEvent(event_id=str(uuid4()), source="agent" if request.role == "main" else "worker",
                               source_key=request.run_id + ":final", kind="run.finished", goal_id=request.goal_id,
                               run_id=request.run_id, sequence=0, payload={"status": "success", "fence": request.fence},
                               created_at=self.clock.now())

    async def stop(self, run_id):
        self.stopped.append(run_id)
        if self.ready:
            self.ready.set()


def build(case, store, blocked=False, empty=False):
    cls = component("attention.runtime.supervisor").RunSupervisor
    item = setup_goal(case, store)
    with store.transaction() as connection:
        connection.execute("DELETE FROM runs WHERE run_id='r1'")
    adapter = LocalAdapter(case.clock, blocked, empty)
    quota = component("attention.runtime.quota").QuotaGate(store, RuntimeSettings(), case.clock)
    supervisor = cls(store, case.repo, quota, item.policy, adapter, case.clock)
    req = RunRequest(run_id="run1", goal_id="g1", role="main", worker_id=None, parent_run_id=None, session_id=None,
                     cwd=item.workspace, grant_id=item.grant_id, fence=1, input_event_ids=[], purpose="work", profile_id="p1")
    return SimpleNamespace(supervisor=supervisor, adapter=adapter, request=req, item=item)


async def wait_state(store, ident, wanted):
    for _ in range(200):
        with store.transaction() as connection:
            row = connection.execute("SELECT state FROM runs WHERE run_id=?", (ident,)).fetchone()
        if row and row[0] in wanted:
            return row[0]
        await asyncio.sleep(0.005)
    raise AssertionError("Expected run state not reached")


def test_inspection_cursor_advances_only_after_successful_finite_secretary_turn(case,store):
    import json
    from attention.daemon import build_host
    from attention.goals.secretary import PERIODIC_PURPOSE
    host=build_host(case.paths,RuntimeSettings());host.clock=host.store.clock=host.supervisor.clock=case.clock
    host.adapter=host.supervisor.adapter=LocalAdapter(case.clock)
    event=RuntimeEvent(event_id='inspection-turn',source='timer',source_key='inspection-turn',kind='timer.due',goal_id='__office__',payload={'purpose':PERIODIC_PURPOSE},created_at=case.clock.now())
    from attention.contracts import ActorContext
    host.store.ingest(event,ActorContext(kind='host',actor_id='fixture'))
    async def scenario():
        result=await host._advance([event]);assert result['started']
        await asyncio.gather(*list(host.supervisor.tasks.values()))
    try:
        asyncio.run(scenario())
        with host.store.transaction() as db:assert db.execute("SELECT value_json FROM settings WHERE key='inspection_completed_cursor'").fetchone() is not None
    finally:host.store.close()


def test_no_completion_from_transport_success(case, store):
    unit = build(case, store)
    async def scenario():
        ident = await unit.supervisor.start(unit.request)
        assert await wait_state(store, ident, {"succeeded", "failed"}) == "succeeded"
    asyncio.run(scenario())
    assert case.repo.ledger.item("t-research")["stage"] == "planned"


def test_missing_final_event_is_failed_run(case, store):
    unit = build(case, store, empty=True)
    async def scenario():
        ident = await unit.supervisor.start(unit.request)
        assert await wait_state(store, ident, {"succeeded", "failed"}) == "failed"
    asyncio.run(scenario())


def test_cancel_revokes_running_tools(case, store):
    unit = build(case, store, blocked=True)
    async def scenario():
        ident = await unit.supervisor.start(unit.request)
        await asyncio.sleep(0)
        await unit.supervisor.pause_goal("g1")
        assert await wait_state(store, ident, {"cancelled"}) == "cancelled"
    asyncio.run(scenario())
    assert "run1" in unit.adapter.stopped
    with store.transaction() as connection:
        assert connection.execute("SELECT state FROM goal_contracts WHERE goal_id='g1'").fetchone()[0] == "paused"


def test_late_worker_result_cannot_write_current_goal(case, store):
    unit = build(case, store, blocked=True)
    store.put_checkpoint("g1", {"fence": 1, "completed": ["first"]})
    async def scenario():
        await unit.supervisor.start(unit.request)
        await asyncio.sleep(0)
        await unit.supervisor.pause_goal("g1")
    asyncio.run(scenario())
    assert case.repo.ledger.item("t-research")["stage"] != "completed"
    assert store.get_checkpoint("g1")["completed"] == ["first"]
    assert store.get_checkpoint("g1")["fence"] == 2


def test_sleep_expires_run_without_losing_checkpoint(case, store):
    unit = build(case, store, blocked=True)
    store.put_checkpoint("g1", {"fence": 1, "completed": ["sources"]})
    async def scenario():
        await unit.supervisor.start(unit.request)
        await asyncio.sleep(0)
        case.clock.advance(3600)
        await unit.supervisor.reconcile()
        assert await wait_state(store, "run1", {"interrupted"}) == "interrupted"
    asyncio.run(scenario())
    assert store.get_checkpoint("g1")["completed"] == ["sources"]


def test_invalid_grant_cannot_start(case, store):
    unit = build(case, store)
    async def scenario():
        with pytest.raises(PermissionError):
            await unit.supervisor.start(unit.request.model_copy(update={"grant_id": "unknown"}))
    asyncio.run(scenario())


def test_checkpoint_refuses_old_fence(case, store):
    unit = build(case, store)
    service = component("attention.goals.checkpoints").CheckpointService(store)
    with store.transaction() as connection:
        connection.execute("UPDATE goal_contracts SET fence=2 WHERE goal_id='g1'")
    with pytest.raises(ValueError):
        service.save("g1", 1, {"completed": ["stale"]})
    assert service.load("g1") is None


def test_main_can_end_waiting_without_goal_done(case, store):
    unit = build(case, store)
    decisions = component("attention.goals.decisions").DecisionService(store)
    decisions.create("g1", "Choose next direction", {"kind": "clarification"})
    async def scenario():
        ident = await unit.supervisor.start(unit.request)
        assert await wait_state(store, ident, {"succeeded", "failed", "waiting_user"}) == "waiting_user"
    asyncio.run(scenario())
    assert case.repo.ledger.item("t-research")["stage"] != "completed"


def test_same_write_root_not_concurrent(case, store):
    unit = build(case, store, blocked=True)
    first = unit.request.model_copy(update={"role": "worker", "worker_id": "w1", "run_id": "w1"})
    second = first.model_copy(update={"worker_id": "w2", "run_id": "w2"})
    async def scenario():
        await unit.supervisor.start(first)
        await asyncio.sleep(0)
        with pytest.raises(PermissionError):
            await unit.supervisor.start(second)
        await unit.supervisor.request_stop("w1", "cancelled")
    asyncio.run(scenario())
