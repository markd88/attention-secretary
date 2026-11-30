"""The secretary Host over the shared fixtures, with a registered goal g1; only model execution is scripted."""
from __future__ import annotations

import asyncio
import json
from uuid import uuid4

from conftest import component
from attention.contracts import RuntimeEvent, RuntimeSettings
from test_authorization import setup_goal


class ScriptedModel:
    """Ends every run successfully without tool calls; tests replace run() to script behaviour."""

    def __init__(self, clock):
        self.clock = clock
        self.calls = []
        self.processes = {}

    async def run(self, request, context):
        self.calls.append(request)
        yield RuntimeEvent(event_id=str(uuid4()), source="agent" if request.role == "main" else "worker",
                           source_key=request.run_id + ":result", kind="run.finished", goal_id=request.goal_id,
                           run_id=request.run_id, sequence=0,
                           payload={"status": "success", "session_id": "owned-main-session", "fence": context.fence},
                           created_at=self.clock.now())

    async def stop(self, run_id):
        return None


def make_host(case, store, activate=True):
    secretary = component("attention.goals.secretary")
    item = setup_goal(case, store)
    with store.transaction() as connection:
        connection.execute("DELETE FROM runs WHERE run_id='r1'")
        body = json.loads(connection.execute("SELECT contract_json FROM goal_contracts WHERE goal_id='g1'").fetchone()[0])
        body["criteria"] = [{"id": "citations", "kind": "citations"}]
        connection.execute("UPDATE goal_contracts SET contract_json=?,state=? WHERE goal_id='g1'",
                           (json.dumps(body), "active" if activate else "inactive"))
    policy = secretary.SecretaryPolicy(case.repo, store)
    quota = component("attention.runtime.quota").QuotaGate(store, RuntimeSettings(), case.clock)
    model = ScriptedModel(case.clock)
    supervisor = component("attention.runtime.supervisor").RunSupervisor(store, case.repo, quota, policy, model, case.clock)
    sources = component("attention.research.sources").SourceRegistry(store, case.paths)
    artifacts = component("attention.research.artifacts").ArtifactStore(store, case.paths)
    decisions = component("attention.goals.decisions").DecisionService(store)
    host = secretary.SecretaryCoordinator(case.repo, store, policy, decisions, supervisor,
                                          artifacts, sources, model, case.clock)
    return host, model


async def settle(host, rounds=8):
    for _ in range(rounds):
        await host.tick()
        for _ in range(10):
            await asyncio.sleep(0)
