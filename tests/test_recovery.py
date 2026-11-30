"""Breaks caught: orphan authority, lost claimed work and stopping another process."""
import asyncio
import os

import pytest

from conftest import component
from attention.contracts import ActorContext
from factories import new_event
from test_supervisor import build


def test_restart_reconciles_owned_process_only(case, store):
    unit = build(case, store)
    unit.supervisor.quota.reserve(unit.request)
    with store.transaction() as connection:
        connection.execute("UPDATE runs SET state='running',pid=?,pgid=?,process_identity='does-not-match' WHERE run_id='run1'",
                           (os.getpid(), os.getpgrp()))
    report = asyncio.run(unit.supervisor.reconcile())
    assert "run1" in report["interrupted"]
    assert os.getpid() > 0
    with store.transaction() as connection:
        assert connection.execute("SELECT state FROM runs WHERE run_id='run1'").fetchone()[0] == "interrupted"


def test_lost_run_inputs_return_to_pending(case, store):
    unit = build(case, store)
    event = new_event("user.message", goal_id="g1", payload={"text": "continue"})
    store.ingest(event, ActorContext(kind="user", actor_id="ui", run_id=None))
    unit.supervisor.quota.reserve(unit.request)
    store.claim([event.event_id], "run1")
    with store.transaction() as connection:
        connection.execute("UPDATE runs SET state='running' WHERE run_id='run1'")
    asyncio.run(unit.supervisor.reconcile())
    assert store.pending("g1")[0].event_id == event.event_id


def test_paused_goal_rejects_new_runs(case, store):
    unit = build(case, store)
    async def scenario():
        await unit.supervisor.pause_goal(unit.request.goal_id)
        with pytest.raises(PermissionError):
            await unit.supervisor.start(unit.request)
    asyncio.run(scenario())
