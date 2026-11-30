"""Results live with their task: the task detail lists what its executions produced and drafts that cite it."""
from factories import seed
from fastapi.testclient import TestClient

from attention.api.routes import create_app
from attention.contracts import ActorContext, RuntimeSettings
from attention.daemon import build_host
from attention.runtime.inbox import Inbox

USER = ActorContext(kind="user", actor_id="ui")


def test_task_detail_lists_only_that_tasks_results(case):
    host = seed(build_host(case.paths, RuntimeSettings()))
    app = create_app(host, case.paths, RuntimeSettings())
    app.state.auth.bind_origin("http://127.0.0.1:8765")
    client = TestClient(app, base_url="http://127.0.0.1:8765")
    headers = {"Authorization": "Bearer " + app.state.auth.ui_token, "Origin": "http://127.0.0.1:8765"}
    ref = Inbox(host.store).receive_user_message("两件事", USER)
    mine = host.ledger.create_item({"title": "调研 Searchhack"}, USER, [ref])
    other = host.ledger.create_item({"title": "订机票"}, USER, [ref])
    execution = host.executions.link_user_session(mine["id"], "s-1", "/tmp", USER)

    produced = host.artifacts.save(execution["execution_id"], "run-1", b"# report", "report", [])
    drafted = host.artifacts.save("__office__", "run-2", b"# draft", "draft", [mine["id"]])
    host.artifacts.save("__office__", "run-3", b"# unrelated", "report", [other["id"]])

    results = client.get(f"/v1/items/{mine['id']}", headers=headers).json()["results"]
    assert {result["artifact_id"] for result in results} == {produced.artifact_id, drafted.artifact_id}
    assert client.get(f"/v1/items/{other['id']}", headers=headers).json()["results"][0]["kind"] == "report"
    assert client.get(f"/v1/artifacts/{produced.artifact_id}", headers=headers).text == "# report"
    host.store.close()
