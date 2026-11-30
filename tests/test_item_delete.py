"""Deleting a task hides it from every view but keeps its record and history; only the user may do it."""
from factories import seed
from fastapi.testclient import TestClient
import pytest

from attention.api.routes import create_app
from attention.contracts import ActorContext, RuntimeSettings
from attention.daemon import build_host


@pytest.fixture
def client(case):
    host = seed(build_host(case.paths, RuntimeSettings()))
    app = create_app(host, case.paths, RuntimeSettings())
    app.state.auth.bind_origin("http://127.0.0.1:8765")
    test_client = TestClient(app, base_url="http://127.0.0.1:8765")
    test_client.headers.update({"Authorization": "Bearer " + app.state.auth.ui_token, "Origin": "http://127.0.0.1:8765"})
    test_client.host = host
    yield test_client
    host.store.close()


def test_user_deletes_a_task_it_disappears_but_history_stays(client):
    host = client.host
    before = client.get("/v1/items").json()["total"]
    item = host.ledger.item("t-code")
    response = client.post("/v1/items/t-code/delete", json={"expected_revision": item["revision"]})
    assert response.status_code == 200, response.text
    assert client.get("/v1/items").json()["total"] == before - 1
    assert all(entry["id"] != "t-code" for entry in client.get("/v1/secretary").json()["items"]["items"])
    record = host.ledger.record("t-code")
    assert record["archived"] is True
    assert host.ledger.history("t-code")[0]["kind"] == "archived"
    # The deletion is recorded as the user's word but doesn't wake the secretary.
    assert [e for e in host.store.pending() if "deletion" in str(e.payload.get("text", ""))] == []
    source = host.ledger.history("t-code")[0]["source_refs"][0]
    with host.store.transaction() as connection:
        row = connection.execute("SELECT state,source FROM inbox_events WHERE event_id=?", (source,)).fetchone()
    assert tuple(row) == ("processed", "user")


def test_stale_revision_is_refused(client, monkeypatch):
    calls = []
    async def stop(*args):
        calls.append(args)
    monkeypatch.setattr(client.host, "stop_item_executions", stop)
    item = client.host.ledger.item("t-code")
    with client.host.store.transaction() as connection:
        before = connection.execute("SELECT COUNT(*) FROM inbox_events").fetchone()[0]
    response = client.post("/v1/items/t-code/delete", json={"expected_revision": item["revision"] + 3})
    assert response.status_code == 409
    assert calls == []
    assert client.host.ledger.record("t-code")["archived"] is False
    with client.host.store.transaction() as connection:
        assert connection.execute("SELECT COUNT(*) FROM inbox_events").fetchone()[0] == before


def test_valid_delete_persists_intent_before_stopping_execution(client, monkeypatch):
    observed = []
    async def stop(item_id, actor):
        observed.append(client.host.ledger.record(item_id)["archived"])
    monkeypatch.setattr(client.host, "stop_item_executions", stop)
    item = client.host.ledger.item("t-code")
    result = client.post("/v1/items/t-code/delete", json={"expected_revision": item["revision"]})
    assert result.status_code == 200
    assert observed == [True]


def test_persisted_delete_stop_is_recovered_and_unprivileged_host_cannot_revoke(client, monkeypatch):
    import asyncio
    from attention.goals.executions import ExecutionRegistry
    host = client.host
    user = ActorContext(kind="user", actor_id="ui")
    item = host.ledger.item("t-code")
    execution = host.executions.create("t-code", "work", "result", user, mode="external")
    actor = ActorContext(kind="host", actor_id="recovery")
    with pytest.raises(PermissionError):
        host.executions.revoke(execution["execution_id"], actor)
    original_stop = host.stop_item_executions
    async def interrupted_stop(*args):
        pass  # simulate death after durable deletion, before stopping
    monkeypatch.setattr(host, "stop_item_executions", interrupted_stop)
    result = client.post("/v1/items/t-code/delete", json={"expected_revision": item["revision"]})
    assert result.status_code == 200
    assert host.executions.get(execution["execution_id"])["state"] != "stopped"
    monkeypatch.setattr(host, "stop_item_executions", original_stop)
    asyncio.run(host._recover_item_stops())
    assert host.executions.get(execution["execution_id"])["state"] == "stopped"
    with host.store.transaction() as connection:
        assert connection.execute("SELECT 1 FROM settings WHERE key='pending_item_stop:t-code'").fetchone() is None
    asyncio.run(host._recover_item_stops())  # idempotent after completion


def test_removed_recovery_routes_cannot_restore_a_deleted_item(client):
    host = client.host
    item = host.ledger.item("t-code")
    assert client.post("/v1/items/t-code/delete", json={"expected_revision": item["revision"]}).status_code == 200
    archived = host.ledger.record("t-code")
    history = host.ledger.history("t-code")
    with host.store.transaction() as db:
        inbox_count = db.execute("SELECT COUNT(*) FROM inbox_events").fetchone()[0]
    assert client.get("/v1/archived-items").status_code == 404
    result = client.post("/v1/items/t-code/restore", json={"expected_revision": archived["revision"]})
    assert result.status_code == 404
    assert host.ledger.record("t-code") == archived
    assert host.ledger.history("t-code") == history
    with host.store.transaction() as db:
        assert db.execute("SELECT COUNT(*) FROM inbox_events").fetchone()[0] == inbox_count
    assert host.supervisor.tasks == {}


def test_delete_revokes_every_execution_beyond_default_page(client):
    host=client.host
    user=ActorContext(kind="user",actor_id="ui")
    for n in range(205):host.executions.create("t-code",f"external task {n}","result",user,mode="external")
    item=host.ledger.item("t-code")
    assert client.post("/v1/items/t-code/delete",json={"expected_revision":item["revision"]}).status_code==200
    with host.store.transaction() as connection:
        assert connection.execute("SELECT COUNT(*) FROM executions WHERE item_id='t-code' AND state!='stopped'").fetchone()[0]==0


def test_secretary_cannot_delete_tasks(client):
    host = client.host
    item = host.ledger.item("t-code")
    with pytest.raises(PermissionError):
        host.ledger.archive_item("t-code", item["revision"], ActorContext(kind="main", actor_id="main", run_id="r"), [])
