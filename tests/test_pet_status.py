"""The desktop pet reads two numbers from /v1/status: what is waiting on the user and how many items they accepted."""
from factories import seed
from fastapi.testclient import TestClient
import pytest

from attention.api.routes import create_app
from attention.contracts import ActorContext, RuntimeSettings
from attention.daemon import build_host
from attention.runtime.inbox import Inbox


def service(client, headers):
    return client.get("/v1/status", headers=headers).json()["service"]


def test_actionable_results_and_api_pages_do_not_omit_items_beyond_200(case):
    host=build_host(case.paths,RuntimeSettings())
    app=create_app(host,case.paths,RuntimeSettings());app.state.auth.bind_origin("http://127.0.0.1:8765")
    client=TestClient(app,base_url="http://127.0.0.1:8765")
    headers={"Authorization":"Bearer "+app.state.auth.ui_token}
    user=ActorContext(kind="user",actor_id="ui")
    ref=Inbox(host.store).receive_user_message("synthetic batch",user)
    for n in range(205):host.ledger.create_item({"title":f"item {n}","stage":"result_ready"},user,[ref])
    first=client.get("/v1/items?limit=200",headers=headers).json()
    second=client.get("/v1/items?limit=200&offset=200",headers=headers).json()
    assert len(first["items"])==200 and len(second["items"])==5
    assert len({x["id"] for x in first["items"]+second["items"]})==205
    assert service(client,headers)["results_to_review_count"]==205
    host.store.close()


def test_item_pages_reject_changed_snapshot_and_return_latest_prefix(case):
    host = build_host(case.paths, RuntimeSettings())
    user = ActorContext(kind="user", actor_id="ui")
    ref = Inbox(host.store).receive_user_message("paging regression", user)
    try:
        created = [host.ledger.create_item({"title":f"page {n}"},user,[ref]) for n in range(205)]
        first = host.ledger.list_items(limit=200)
        assert len(first["snapshot"]) == 64
        second = host.ledger.list_items(limit=200,offset=200,snapshot=first["snapshot"])
        assert len({x["id"] for x in first["items"] + second["items"]}) == 205
        changed = created[-1]
        host.ledger.update_item(changed["id"],{"title":"latest title"},changed["revision"],user,[ref])
        with pytest.raises(ValueError,match="snapshot changed"):
            host.ledger.list_items(limit=200,offset=200,snapshot=first["snapshot"])
        latest = host.ledger.list_items(limit=200)
        assert latest["snapshot"] != first["snapshot"]
        assert any(x["title"] == "latest title" for x in latest["items"])
    finally:
        host.store.close()


def test_actual_item_page_snapshot_refresh_and_race_handling():
    from pathlib import Path
    import shutil
    import subprocess
    if not shutil.which("node"):
        pytest.skip("node required")
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(["node",str(root/"tests/js/item_paging_harness.js"),str(root/"src/attention/resources/web/secretary.js")],capture_output=True,text=True,timeout=10)
    assert result.returncode == 0,result.stdout+result.stderr


def test_status_counts_results_waiting_and_items_accepted(case):
    host = seed(build_host(case.paths, RuntimeSettings()))
    app = create_app(host, case.paths, RuntimeSettings())
    app.state.auth.bind_origin("http://127.0.0.1:8765")
    client = TestClient(app, base_url="http://127.0.0.1:8765")
    headers = {"Authorization": "Bearer " + app.state.auth.ui_token, "Origin": "http://127.0.0.1:8765"}
    user = ActorContext(kind="user", actor_id="ui")
    ref = Inbox(host.store).receive_user_message("两件事", user)
    before = service(client, headers)

    ready = host.ledger.create_item({"title": "看调研结论", "stage": "result_ready", "next_action": "3 个方向整理好了，等你挑一个"}, user, [ref])
    host.ledger.create_item({"title": "订机票", "stage": "planned"}, user, [ref])
    after = service(client, headers)
    assert after["waiting_on_you"] == before["waiting_on_you"] + 1
    assert after["results_to_review_count"] == 1
    actions = client.get("/v1/status", headers=headers).json()["actionable"]
    office = client.get("/v1/secretary", headers=headers).json()
    assert actions == office["actionable"]
    assert actions["results"][0]["item_id"] == ready["id"]
    assert actions["results"][0]["next_action"] == "3 个方向整理好了，等你挑一个"   # the home card shows the conclusion
    decision = host.decisions.create("__office__", "Need a decision too", {"kind": "clarification"})
    with host.store.transaction() as connection:
        connection.execute("INSERT INTO secretary_decisions(decision_id,item_id,action) VALUES (?,?,?)", (decision,ready["id"],"clarification"))
    assert service(client,headers)["waiting_on_you"] == after["waiting_on_you"]  # same item counts once
    rows = client.get("/v1/status", headers=headers).json()["actionable"]["waiting_items"]
    assert rows == [{"item_id": ready["id"], "title": "看调研结论", "description": "Need a decision too",
                        "question": "Need a decision too"}]   # answered in the secretary chat (#4)
    host.decisions.resolve(decision,{"approved":False},user,client.get("/v1/status",headers=headers).json()["decisions"][0]["payload_hash"])

    def waiting_items():
        return client.get("/v1/status", headers=headers).json()["actionable"]["waiting_items"]

    assert waiting_items()[0]["description"] == ready["next_action"]
    ready = host.ledger.update_item(ready["id"], {"stage": "in_progress"}, ready["revision"], user, [ref])
    assert waiting_items() == []
    host.ledger.update_item(ready["id"], {"stage": "completed"}, ready["revision"], user, [ref])
    assert not client.get("/v1/status", headers=headers).json()["actionable"]["waiting_items"]
    done = service(client, headers)
    assert done["waiting_on_you"] == before["waiting_on_you"]
    assert done["completed_count"] == before["completed_count"] + 1
    host.store.close()


def test_window_refresh_keeps_done_items_off_the_all_items_list(case):
    """The window refreshes from /v1/secretary; that refresh must not put finished work back on the list."""
    host=build_host(case.paths,RuntimeSettings())
    app=create_app(host,case.paths,RuntimeSettings());app.state.auth.bind_origin("http://127.0.0.1:8765")
    client=TestClient(app,base_url="http://127.0.0.1:8765")
    headers={"Authorization":"Bearer "+app.state.auth.ui_token}
    user=ActorContext(kind="user",actor_id="ui")
    ref=Inbox(host.store).receive_user_message("two things",user)
    for title,stage in [("open","planned"),("done","completed")]:
        host.ledger.create_item({"title":title,"stage":stage},user,[ref])
    view=client.get("/v1/secretary",headers=headers).json()
    assert [x["title"] for x in view["open_items"]["items"]]==["open"]
    assert view["open_items"]["total"]==1
    assert {x["title"] for x in view["items"]["items"]}=={"open","done"}  # lookups still see everything
    host.store.close()


def test_window_refresh_feeds_the_all_items_list_open_work_only():
    from pathlib import Path
    source=(Path(__file__).resolve().parents[1]/"src/attention/resources/web/secretary.js").read_text()
    assert "syncItemPage(office.open_items)" in source
    assert "syncItemPage(office.items)" not in source
