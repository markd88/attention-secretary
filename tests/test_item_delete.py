"""An item ends in one of two ways: done (it moves to the 已完成 page) or deleted for good.

Deleting erases everything the secretary kept about the item: its record, history, follow-ups, Today marks and pending
questions. What belongs to the task itself stays: the project folder, the executors and what they made. Only the user
deletes; the secretary can only put a confirmation card in front of them.
"""
import asyncio
import json
from datetime import timedelta

from factories import seed
from fastapi.testclient import TestClient
import pytest

from attention.api.routes import create_app
from attention.contracts import ActorContext, RunContext, RuntimeEvent, RuntimeSettings
from attention.daemon import build_host
from attention.runtime.inbox import Inbox
from attention.today import TodayMarks

USER = ActorContext(kind="user", actor_id="ui")
MAIN = RunContext(goal_id="__office__", run_id="r-main", actor_id="main", role="main", grant_id="__office__", fence=1)


@pytest.fixture
def client(case):
    host = seed(build_host(case.paths, RuntimeSettings()))
    host._ensure_secretary()
    with host.store.transaction() as connection:
        connection.execute(
            "INSERT INTO runs(run_id,goal_id,role,grant_id,fence,state,cwd,purpose,profile_id,input_event_ids_json,created_at) "
            "VALUES ('r-main','__office__','main','__office__',1,'running','/tmp','t','p','[]',?)", (host.clock.now().isoformat(),))
    app = create_app(host, case.paths, RuntimeSettings())
    app.state.auth.bind_origin("http://127.0.0.1:8765")
    test_client = TestClient(app, base_url="http://127.0.0.1:8765")
    test_client.headers.update({"Authorization": "Bearer " + app.state.auth.ui_token, "Origin": "http://127.0.0.1:8765"})
    test_client.host = host
    yield test_client
    host.store.close()


def delete(client, ident):
    return client.post(f"/v1/items/{ident}/delete", json={"expected_revision": client.host.ledger.item(ident)["revision"]})


def typed(host, text):
    """A message the user typed to the secretary themself."""
    event = RuntimeEvent(event_id="typed-" + str(abs(hash(text))), source="user", source_key="typed:" + text, kind="user.typed",
                         payload={"text": text, "terminal": "secretary"}, created_at=host.clock.now())
    return host.store.ingest(event, ActorContext(kind="user", actor_id="terminal:secretary"))


def setting(host, key):
    with host.store.transaction() as connection:
        row = connection.execute("SELECT value_json FROM settings WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


# ---- deleting ---------------------------------------------------------------------------------------------------

def test_deleting_erases_what_the_secretary_kept_about_the_item(client):
    host = client.host
    host.followups.set("t-code", host.clock.now() + timedelta(days=2), "check the review", USER)
    TodayMarks(host.store, host.clock).mark("t-code", "progress", "halfway", text="Improve example code")
    host.initiatives.claim("t-code", "declined")
    assert delete(client, "t-code").status_code == 200

    record = host.ledger.record("t-code")
    assert record["archived"] is True
    assert "Improve example code" not in json.dumps(record["data"])          # the title and notes are gone
    history = host.ledger.history("t-code")
    assert [entry["kind"] for entry in history] == ["deleted"]              # earlier versions are gone too
    assert "Improve example code" not in json.dumps(history)
    with host.store.transaction() as connection:
        assert connection.execute("SELECT 1 FROM business_search WHERE id='t-code'").fetchone() is None
    assert setting(host, "internal_followup:t-code") is None
    assert "t-code" not in TodayMarks(host.store, host.clock).current()
    assert setting(host, "initiative_claim:t-code") is None
    assert all(item["id"] != "t-code" for item in client.get("/v1/items").json()["items"])
    assert all(item["id"] != "t-code" for item in client.get("/v1/items/done").json()["items"])


def test_deleting_keeps_the_tasks_own_work_and_stops_it(client):
    host = client.host
    execution = host.executions.create("t-code", "work", "result", USER, mode="external")
    assert delete(client, "t-code").status_code == 200
    kept = host.executions.get(execution["execution_id"])
    assert kept["state"] == "stopped"
    assert kept["item_id"] == "t-code"


def test_deleting_removes_the_items_pending_questions(client):
    host = client.host
    asked = host._item_decision(MAIN, "Which reviewer?", {"kind": "choice"}, "t-code")
    assert delete(client, "t-code").status_code == 200
    with host.store.transaction() as connection:
        assert connection.execute("SELECT state FROM decisions WHERE decision_id=?", (asked["decision_id"],)).fetchone()[0] != "pending"
        assert connection.execute("SELECT 1 FROM secretary_decisions WHERE item_id='t-code'").fetchone() is None


def test_a_stale_revision_deletes_nothing(client):
    item = client.host.ledger.item("t-code")
    response = client.post("/v1/items/t-code/delete", json={"expected_revision": item["revision"] + 3})
    assert response.status_code == 409
    assert client.host.ledger.item("t-code")["title"] == "Improve example code"


def test_a_deleted_item_cannot_be_changed_or_followed_up(client):
    host = client.host
    revision = host.ledger.item("t-code")["revision"]
    assert delete(client, "t-code").status_code == 200
    assert client.post("/v1/items/t-code", json={"fields": {"title": "back"}, "expected_revision": revision + 1}).status_code == 409
    with pytest.raises(ValueError):
        host.followups.set("t-code", host.clock.now() + timedelta(days=1), "again", USER)


def test_the_same_request_after_a_delete_makes_a_new_item(client):
    host = client.host
    ref = Inbox(host.store).receive_user_message("add: renew passport", USER)
    first = host.ledger.create_item({"title": "Renew passport", "kind": "task"}, USER, [ref])
    client.post(f"/v1/items/{first['id']}/delete", json={"expected_revision": first["revision"]})
    again = host.ledger.create_item({"title": "Renew passport", "kind": "task"}, USER, [ref])
    assert again["id"] != first["id"] and again["title"] == "Renew passport" and not again["archived"]


def test_only_the_user_deletes(client):
    host = client.host
    item = host.ledger.item("t-code")
    with pytest.raises(PermissionError):
        host.ledger.delete_item("t-code", item["revision"], ActorContext(kind="main", actor_id="main", run_id="r"))


def test_a_delete_interrupted_before_stopping_finishes_on_the_next_tick(client, monkeypatch):
    host = client.host
    execution = host.executions.create("t-code", "work", "result", USER, mode="external")
    original = host.stop_item_executions

    async def interrupted(*args):
        pass
    monkeypatch.setattr(host, "stop_item_executions", interrupted)
    assert delete(client, "t-code").status_code == 200
    assert host.executions.get(execution["execution_id"])["state"] != "stopped"
    monkeypatch.setattr(host, "stop_item_executions", original)
    asyncio.run(host._recover_item_stops())
    assert host.executions.get(execution["execution_id"])["state"] == "stopped"
    assert setting(host, "pending_item_stop:t-code") is None


# ---- the secretary asks, the user confirms ------------------------------------------------------------------------

def test_the_secretary_puts_up_a_confirmation_card_instead_of_deleting(client):
    host = client.host
    asked = typed(host, "迁移文件那个不做了，删了吧")
    card = host._request_delete_item(MAIN, "t-code", [asked])
    assert card["status"] == "waiting_user"
    assert host.ledger.item("t-code")["archived"] is False                 # nothing is deleted yet
    decision = next(d for d in client.get("/v1/status").json()["decisions"] if d["decision_id"] == card["decision_id"])
    assert decision["proposal"] == {"kind": "delete_item", "item_id": "t-code", "title": "Improve example code"}
    assert decision["item_id"] == "t-code"


def test_the_secretary_needs_the_users_own_words_to_ask(client):
    with pytest.raises(PermissionError):
        client.host._request_delete_item(MAIN, "t-code", [])


def test_confirming_the_card_deletes_and_keeping_it_does_not(client):
    host = client.host
    card = host._request_delete_item(MAIN, "t-code", [typed(host, "删了吧")])
    decision = next(d for d in client.get("/v1/status").json()["decisions"] if d["decision_id"] == card["decision_id"])
    kept = host._request_delete_item(MAIN, "t-research", [typed(host, "这个也删了吧")])
    other = next(d for d in client.get("/v1/status").json()["decisions"] if d["decision_id"] == kept["decision_id"])

    no = client.post(f"/v1/decisions/{other['decision_id']}/resolve", json={"answer": {"approved": False}, "payload_hash": other["payload_hash"]})
    assert no.status_code == 200 and host.ledger.item("t-research")["archived"] is False
    yes = client.post(f"/v1/decisions/{decision['decision_id']}/resolve", json={"answer": {"approved": True}, "payload_hash": decision["payload_hash"]})
    assert yes.status_code == 200
    assert host.ledger.record("t-code")["archived"] is True
    assert [entry["kind"] for entry in host.ledger.history("t-code")] == ["deleted"]


# ---- done ---------------------------------------------------------------------------------------------------------

def test_done_items_list_newest_first_with_when_they_were_done(client):
    host = client.host
    for ident in ("t-research", "t-code"):
        client.post(f"/v1/items/{ident}", json={"fields": {"stage": "completed"}, "expected_revision": host.ledger.item(ident)["revision"]})
    page = client.get("/v1/items/done").json()
    assert [item["id"] for item in page["items"]] == ["t-code", "t-research"]
    assert all(item["completed_at"] for item in page["items"])
    assert page["total"] == 2
    assert all(item["id"] not in {"t-code", "t-research"} for item in client.get("/v1/items?open_only=true").json()["items"])


def test_restoring_a_done_item_puts_it_back_as_it_was(client):
    host = client.host
    client.post("/v1/items/t-code", json={"fields": {"stage": "in_progress"}, "expected_revision": host.ledger.item("t-code")["revision"]})
    client.post("/v1/items/t-code", json={"fields": {"stage": "completed"}, "expected_revision": host.ledger.item("t-code")["revision"]})
    done = host.ledger.item("t-code")
    assert done["stage_before_done"] == "in_progress"
    restored = client.post("/v1/items/t-code/restore", json={"expected_revision": done["revision"]})
    assert restored.status_code == 200, restored.text
    item = host.ledger.item("t-code")
    assert item["stage"] == "in_progress" and "completed_at" not in item and "stage_before_done" not in item
    assert client.get("/v1/items/done").json()["total"] == 0


def test_an_item_can_no_longer_be_set_to_cancelled(client):
    host = client.host
    response = client.post("/v1/items/t-code", json={"fields": {"stage": "cancelled"}, "expected_revision": host.ledger.item("t-code")["revision"]})
    assert response.status_code in {409, 422}
    assert host.ledger.item("t-code")["stage"] == "planned"


# ---- items from before ------------------------------------------------------------------------------------------

def test_cancelled_and_removed_items_from_before_are_deleted_once(case):
    from factories import set_task
    from attention.business.deletion import delete_closed_leftovers
    host = seed(build_host(case.paths, RuntimeSettings()))
    set_task(host.store, "t-research", stage="cancelled")
    with host.store.transaction() as connection:
        connection.execute("UPDATE business_records SET archived=1 WHERE id='t-code'")
    assert delete_closed_leftovers(host) == 2
    for ident in ("t-research", "t-code"):
        assert [entry["kind"] for entry in host.ledger.history(ident)] == ["deleted"]
    assert delete_closed_leftovers(host) == 0
    host.store.close()


def test_a_leftover_that_cannot_be_deleted_does_not_stop_the_service_from_starting(case, monkeypatch):
    """Review 2026-12-08: the one-time cleanup runs as the upgraded service starts; one bad record must not block it."""
    from factories import set_task
    from attention.business import deletion
    host = seed(build_host(case.paths, RuntimeSettings()))
    set_task(host.store, "t-research", stage="cancelled")
    with host.store.transaction() as connection:
        connection.execute("UPDATE business_records SET archived=1 WHERE id='t-code'")
    real = deletion.delete_item
    def flaky(host_, item_id, *args):
        if item_id == "t-code":
            raise ValueError("Record exceeds the supported size")
        return real(host_, item_id, *args)
    monkeypatch.setattr(deletion, "delete_item", flaky)
    assert deletion.delete_closed_leftovers(host) == 1
    assert [entry["kind"] for entry in host.ledger.history("t-research")] == ["deleted"]
    monkeypatch.setattr(deletion, "delete_item", real)
    assert deletion.delete_closed_leftovers(host) == 1   # the one that failed is tried again on the next start
    assert deletion.delete_closed_leftovers(host) == 0
    host.store.close()


def test_deleting_leaves_messages_the_secretary_is_still_handling(client):
    """An edit right before the delete may already be on its way to the secretary; pulling it out would break that."""
    host = client.host
    pending = Inbox(host.store).receive_user_message("Explicit item update", USER, "t-code")
    assert delete(client, "t-code").status_code == 200
    with host.store.transaction() as connection:
        assert connection.execute("SELECT state FROM inbox_events WHERE event_id=?", (pending,)).fetchone()[0] == "pending"


def test_deleting_closes_questions_its_executors_asked(client):
    host = client.host
    execution = host.executions.create("t-code", "work", "result", USER, mode="external")
    asked = host.decisions.create(execution["execution_id"], "Run failed: retry?", {"kind": "run_failure"})
    assert delete(client, "t-code").status_code == 200
    with host.store.transaction() as connection:
        assert connection.execute("SELECT state FROM decisions WHERE decision_id=?", (asked,)).fetchone()[0] == "rejected"

