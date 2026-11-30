"""A failed Host tool call tells the agent why, so it can correct itself instead of guessing."""
from factories import seed
from fastapi.testclient import TestClient

from attention.api.routes import create_app
from attention.contracts import RunContext, RuntimeSettings
from attention.daemon import build_host


def test_tool_failure_returns_the_actual_reason(case):
    host = seed(build_host(case.paths, RuntimeSettings()))
    try:
        host._ensure_secretary()
        app = create_app(host, case.paths, RuntimeSettings())
        app.state.auth.bind_origin("http://127.0.0.1:8765")
        client = TestClient(app, base_url="http://127.0.0.1:8765")
        context = RunContext(goal_id="__office__", run_id="r-main", actor_id="main", role="main",
                             grant_id="__office__", fence=1)
        token = app.state.auth.issue_run(context)
        with host.store.transaction() as connection:
            connection.execute(
                "INSERT INTO runs(run_id,goal_id,role,grant_id,fence,state,cwd,purpose,profile_id,input_event_ids_json,created_at) "
                "VALUES ('r-main','__office__','main','__office__',1,'running','/tmp','t','p','[]',?)",
                (host.clock.now().isoformat(),))
        item = host.ledger.item("t-research")
        response = client.post("/v1/tools/call", headers={"Authorization": "Bearer " + token}, json={
            "name": "update_item",
            "arguments": {"item_id": "t-research", "fields": {"next_action": "x"},
                          "expected_revision": item["revision"], "source_refs": []}})
    finally:
        host.store.close()
    body = response.json()
    assert body["status"] == "error"
    # The real failure seen with the live model: an update without a source reference.
    assert "source reference" in body["reason"].lower()
