"""Breaks caught: unauthorized local control, worker-admin access and implicit model work."""
import json

import pytest
from fastapi.testclient import TestClient

from conftest import component
from attention.contracts import RunContext, RuntimeSettings
from secretary_host import make_host


def api(case, store):
    host, model = make_host(case, store, activate=False)
    app = component("attention.api.routes").create_app(host, case.paths, RuntimeSettings())
    app.state.auth.bind_origin("http://127.0.0.1:8765")
    client = TestClient(app, base_url="http://127.0.0.1:8765")
    headers = {"Authorization": "Bearer " + app.state.auth.ui_token, "Origin": "http://127.0.0.1:8765"}
    return app, client, headers, host, model


def test_loopback_auth_and_origin_required(case, store):
    app, client, headers, host, model = api(case, store)
    assert client.get("/v1/status").status_code == 401
    wrong = {**headers, "Origin": "https://untrusted.example"}
    assert client.get("/v1/status", headers=wrong).status_code == 403
    assert client.get("/v1/status", headers=headers).status_code == 200


def test_worker_token_cannot_resolve_decision(case, store):
    app, client, headers, host, model = api(case, store)
    ident = host.decisions.create("g1", "Choose", {"kind": "clarification"})
    worker = RunContext(goal_id="g1", run_id="r1", actor_id="w1", role="worker", grant_id="grant1", fence=1)
    token = app.state.auth.issue_run(worker)
    response = client.post(f"/v1/decisions/{ident}/resolve", headers={**headers, "Authorization": "Bearer " + token},
                           json={"answer": {"approved": True}, "payload_hash": "unused"})
    assert response.status_code == 403


def test_status_says_the_secretary_cannot_start_until_a_tool_is_chosen_and_enabled(case, store):
    from attention.contracts import ConnectionProfile
    from pathlib import Path
    app,client,headers,host,model = api(case,store)
    secretary = lambda: client.get('/v1/status',headers=headers).json()['service']['secretary']
    assert secretary() == {"state": "attention", "reason": "not_started", "target": "settings"}   # no tool chosen
    host.adapter.profile = ConnectionProfile(profile_id='selected',cli_path=Path('/usr/bin/true'),model='test')
    assert secretary()["reason"] == "not_started"                                                    # not enabled
    app.state.model_execution_enabled = True
    assert secretary()["state"] != "attention"
    assert model.calls == []


def test_ui_refresh_no_model_call(case, store):
    app, client, headers, host, model = api(case, store)
    for _ in range(3):
        assert client.get("/v1/status", headers=headers).status_code == 200
    assert model.calls == []


def online(app, host):
    from attention.contracts import ConnectionProfile
    from pathlib import Path
    host.adapter.profile = ConnectionProfile(profile_id='selected', cli_path=Path('/usr/bin/true'), model='test')
    app.state.model_execution_enabled = True


def test_decision_answer_bound_to_payload_hash(case, store):
    app, client, headers, host, model = api(case, store)
    ident = host.decisions.create("g1", "Choose", {"kind": "clarification"})
    wrong = client.post(f"/v1/decisions/{ident}/resolve", headers=headers, json={"answer": {"text": "A"}, "payload_hash": "wrong"})
    assert wrong.status_code == 409
    with store.transaction() as connection:
        digest = connection.execute("SELECT payload_hash FROM decisions WHERE decision_id=?", (ident,)).fetchone()[0]
    right = client.post(f"/v1/decisions/{ident}/resolve", headers=headers, json={"answer": {"text": "A"}, "payload_hash": digest})
    assert right.status_code == 200
    assert store.pending("g1")[0].source == "user"


def test_answered_question_is_not_notified_again(case, store):
    from attention.delivery import DeliveryService
    app, client, headers, host, model = api(case, store)
    ident = host.decisions.create("g1", "Choose", {"kind":"clarification"})
    DeliveryService(store).enqueue("g1", {"kind":"decision","text":"Choose","decision_id":ident}, "decision:" + ident)
    with store.transaction() as connection:
        digest = connection.execute("SELECT payload_hash FROM decisions WHERE decision_id=?", (ident,)).fetchone()[0]
    assert client.post(f"/v1/decisions/{ident}/resolve", headers=headers, json={"answer":{"text":"A"},"payload_hash":digest}).status_code == 200
    assert DeliveryService(store).pending() == []
    assert case.repo.ledger.item("t-research")["stage"] == "planned"


def test_control_never_enables_external_writes(case, store):
    app, client, headers, host, model = api(case, store)
    response = client.post("/v1/control", headers=headers, json={"action": "enable_external_writes"})
    assert response.status_code in {400, 422}


def test_writes_require_origin_even_with_ui_token(case, store):
    app, client, headers, host, model = api(case, store)
    headers.pop("Origin")
    ident = host.decisions.create("g1", "Choose", {"kind": "clarification"})
    with store.transaction() as connection:
        digest = connection.execute("SELECT payload_hash FROM decisions WHERE decision_id=?", (ident,)).fetchone()[0]
    answer = {"answer": {"text": "A"}, "payload_hash": digest}
    assert client.post(f"/v1/decisions/{ident}/resolve", headers=headers, json=answer).status_code == 403
    assert store.pending("g1") == []


def test_status_includes_artifact_and_delivery_without_completing_goal(case, store):
    from attention.delivery import DeliveryService
    app, client, headers, host, model = api(case, store)
    item = host.artifacts.save("g1", "r1", b"A draft, not an outcome", "report", [])
    DeliveryService(store).enqueue("g1", {"text": "Draft available"}, "draft-1")
    response = client.get("/v1/status", headers=headers).json()
    assert response["artifacts"][0]["artifact_id"] == item.artifact_id
    assert response["notifications"][0]["message"]["text"] == "Draft available"
    assert response["goals"][0]["state"] == "inactive"
    assert case.repo.ledger.item("t-research")["stage"] == "planned"   # a draft does not complete the task


def test_mcp_config_receives_run_token_not_ui_capability(case, store):
    app, client, headers, host, model = api(case, store)
    context = RunContext(goal_id="g1", run_id="r1", actor_id="main", role="main", grant_id="grant1", fence=1)
    path = host.dispatcher.render_mcp_config(context, host.dispatcher.endpoint)
    config = json.loads(path.read_text())
    context_path = config["mcpServers"]["attention"]["args"][-1]
    bound = json.loads(__import__("pathlib").Path(context_path).read_text())
    assert bound["capability"] != app.state.auth.ui_token
    assert client.post("/v1/tools/call", headers={"Authorization": "Bearer " + bound["capability"]},
                       json={"name": "unknown", "arguments": {}}).json()["status"] == "denied"
    assert client.get("/v1/status", headers={**headers, "Authorization": "Bearer " + bound["capability"]}).status_code == 403


@pytest.mark.parametrize("window", [{}, {"weekday":9,"start":"09:00","end":"17:00"}, {"weekday":0,"start":"99:00","end":"17:00"}, {"weekday":0,"start":"18:00","end":"09:00"}, {"start_at":"2026-11-21T09:00:00","end_at":"2026-11-21T10:00:00"}])
def test_invalid_schedule_window_is_rejected_before_persistence(case, store, window):
    app, client, headers, host, model = api(case, store)
    assert client.post("/v1/settings", headers=headers, json={"availability":[window]}).status_code == 422
    with store.transaction() as connection:
        assert connection.execute("SELECT value_json FROM settings WHERE key='runtime_settings'").fetchone() is None


def test_setting_changes_apply_to_running_host_quota(case, store):
    app, client, headers, host, model = api(case, store)
    response = client.post("/v1/settings", headers=headers, json={"worker_limit": 1})
    assert response.status_code == 200
    assert host.supervisor.quota.settings.worker_limit == 1
    assert client.post("/v1/settings", headers=headers, json={"daily_auto_runs": 1}).status_code == 422


def test_invalid_timezone_cannot_poison_runtime_settings(case, store):
    app, client, headers, host, model = api(case, store)
    assert client.post("/v1/settings", headers=headers, json={"timezone": "not/a/zone"}).status_code == 422
    with store.transaction() as connection:
        assert connection.execute("SELECT value_json FROM settings WHERE key='runtime_settings'").fetchone() is None


def test_legacy_per_goal_routes_are_gone(case, store):
    app, client, headers, host, model = api(case, store)
    assert client.get("/v1/tasks", headers=headers).status_code == 404
    assert client.get("/v1/events", headers=headers).status_code == 404
    assert client.get("/v1/goals/g1", headers=headers).status_code == 404
    assert client.post("/v1/goals/g1/pause", headers=headers).status_code == 404
    assert client.post("/v1/pools", headers=headers, json={"task_ids": ["t-research"], "rule": {}}).status_code == 404
    with store.transaction() as connection:
        assert connection.execute("SELECT COUNT(*) FROM task_pools").fetchone()[0] == 1
