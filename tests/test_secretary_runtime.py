"""Exercise the new Host with real persistence and a scripted engine boundary."""
from factories import seed
import asyncio
import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from attention.api.routes import create_app
from attention.contracts import ActorContext, RuntimeEvent, RuntimeSettings
from attention.daemon import build_host
from attention.runtime.inbox import Inbox


class SecretaryModel:
    processes = {}

    def __init__(self, host, mode="record"):
        self.host, self.mode = host, mode
        self.calls = []
        self.created = False

    async def run(self, request, context):
        self.calls.append(request)
        if request.role == "worker":
            result = await self.host.dispatcher.call(context, "report_progress", {
                "kind": "result_ready", "summary": "A sourced outline is ready",
                "event_key": "outline", "evidence": [],
            })
            assert result["status"] == "ok", result
        else:
            payload = json.loads(request.purpose)
            source = payload["inputs"][0]["id"]
            if not self.created:
                result = await self.host.dispatcher.call(context, "create_item", {
                    "fields": {"title": "An early idea"}, "source_refs": [source], "confirmed_by": source,
                })
                assert result["status"] == "ok", result
                self.item = result["result"]
                self.created = True
                if self.mode == "decision":
                    result = await self.host.dispatcher.call(context, "request_decision", {
                        "question": "Which audience?", "proposal": {"kind": "clarification"},
                        "item_id": self.item["id"],
                    })
                    assert result["status"] == "ok", result
                elif self.mode == "delegate":
                    result = await self.host.dispatcher.call(context, "create_execution", {
                        "item_id": self.item["id"], "objective": "Explore the landscape",
                        "expected_outcome": "A sourced outline", "requested_by": source,
                    })
                    assert result["status"] == "ok", result
            saved = await self.host.dispatcher.call(context, "write_memory", {
                "text": "- waiting for useful input about " + self.item["id"],
                "version": self.host.memory.read("now")["version"],
            })
            assert saved["status"] == "ok", saved
        yield RuntimeEvent(
            event_id=str(uuid4()), source="agent" if request.role == "main" else "worker",
            source_key=request.run_id + ":final", kind="run.finished",
            goal_id=request.goal_id, run_id=request.run_id, sequence=0,
            payload={"status": "success", "session_id": "session-" + request.role,
                     "result": "Recorded progress", "fence": context.fence},
            created_at=self.host.clock.now(),
        )

    async def stop(self, run_id):
        pass


@pytest.fixture
def office(case):
    host = seed(build_host(case.paths, RuntimeSettings()))
    yield host
    host.store.close()


def attach(host, mode="record"):
    model = SecretaryModel(host, mode)
    host.adapter = host.supervisor.adapter = model
    return model


def message(host, text, goal_id=None):
    return Inbox(host.store).receive_user_message(text, ActorContext(kind="user", actor_id="ui"), goal_id)


async def settle(host, rounds=8):
    for _ in range(rounds):
        await host.tick()
        tasks = list(host.supervisor.tasks.values())
        if tasks:
            await asyncio.gather(*tasks)


def test_one_secretary_across_messages_and_relevant_item_context(office):
    model = attach(office)
    message(office, "I have an idea")
    asyncio.run(settle(office))
    message(office, "Another question about this", model.item["id"])
    asyncio.run(settle(office))
    assert len(model.calls) == 2
    assert {request.goal_id for request in model.calls} == {"__office__"}
    assert model.calls[1].session_id == "session-main"
    assert json.loads(model.calls[1].purpose)["memory"]["now"] == f"- waiting for useful input about {model.item['id']}\n"
    assert office.ledger.list_items()["total"] == 3


def test_pending_item_decision_does_not_block_new_messages(office):
    model = attach(office, "decision")
    message(office, "Start exploring")
    asyncio.run(settle(office))
    with office.store.transaction() as connection:
        assert connection.execute("SELECT COUNT(*) FROM decisions WHERE state='pending'").fetchone()[0] == 1
    message(office, "Here is a different thing")
    asyncio.run(settle(office))
    assert len(model.calls) == 2


def test_execution_progress_wakes_same_secretary_without_implicit_acceptance(office):
    model = attach(office, "delegate")
    message(office, "Explore this complex question")
    asyncio.run(settle(office))
    main = [request for request in model.calls if request.role == "main"]
    workers = [request for request in model.calls if request.role == "worker"]
    assert len(workers) == 1
    assert len(main) >= 2
    assert {request.goal_id for request in main} == {"__office__"}
    assert workers[0].goal_id != "__office__"
    execution = office.executions.list()[0]
    assert execution["state"] == "result_ready"
    assert office.ledger.item(model.item["id"])["stage"] != "completed"
    assert any(event["kind"] == "execution.progress" for request in main for event in json.loads(request.purpose)["inputs"])


def test_no_input_and_view_refresh_do_not_start_model(office, case):
    model = attach(office)
    asyncio.run(settle(office))
    app = create_app(office, case.paths, RuntimeSettings())
    app.state.auth.bind_origin("http://127.0.0.1:8765")
    client = TestClient(app, base_url="http://127.0.0.1:8765")
    headers = {"Authorization": "Bearer " + app.state.auth.ui_token}
    assert client.get("/v1/secretary", headers=headers).status_code == 200
    assert client.get("/v1/items", headers=headers).json()["total"] == 2
    assert model.calls == []


def test_reporting_capability_cannot_read_global_data_or_control_user_api(office, case):
    item = office.ledger.item("t-code")
    user = ActorContext(kind="user", actor_id="ui")
    execution = office.executions.create(item["id"], "Investigate", "Findings", user, mode="external")
    grant = office.executions.issue_token(execution["execution_id"], user)
    app = create_app(office, case.paths, RuntimeSettings())
    app.state.auth.bind_origin("http://127.0.0.1:8765")
    client = TestClient(app, base_url="http://127.0.0.1:8765")
    headers = {"Authorization": "Bearer " + grant["token"], "Origin": "http://127.0.0.1:8765"}
    assert client.get("/v1/reporting/handoff", headers=headers).status_code == 200
    assert client.get("/v1/secretary", headers=headers).status_code in {401, 403}
    assert client.post("/v1/control", headers=headers, json={"action": "stop"}).status_code in {401, 403}
    response = client.post("/v1/reporting/progress", headers=headers, json={
        "event_key": "report-1", "sequence": 1, "kind": "milestone", "summary": "Mapped options",
        "occurred_at": office.clock.now().isoformat(),
    })
    assert response.status_code == 200
    assert office.executions.get(execution["execution_id"])["last_sequence"] == 1
