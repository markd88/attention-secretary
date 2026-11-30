"""The window needs a real overview of all work: workstreams, every item, deadlines."""
from factories import seed
from fastapi.testclient import TestClient

from attention.api.routes import create_app
from attention.contracts import ActorContext, RuntimeSettings
from attention.daemon import build_host
from attention.runtime.inbox import Inbox


def test_secretary_view_carries_workstreams_events_and_item_deadlines(case):
    host = seed(build_host(case.paths, RuntimeSettings()))
    try:
        user = ActorContext(kind="user", actor_id="ui")
        ref = Inbox(host.store).receive_user_message("many ideas", user)
        for index in range(120):
            host.ledger.create_item({"title": f"Idea {index}"}, user, [ref])
        app = create_app(host, case.paths, RuntimeSettings())
        app.state.auth.bind_origin("http://127.0.0.1:8765")
        client = TestClient(app, base_url="http://127.0.0.1:8765")
        view = client.get("/v1/secretary", headers={"Authorization": "Bearer " + app.state.auth.ui_token}).json()
    finally:
        host.store.close()
    assert view["workstreams"] == [{"id": "w-demo", "title": "Example work", "status": "active"}]
    assert view["events"][0]["id"] == "e-start" and view["events"][0]["planned"]["start"] == "2026-12-07"
    assert view["items"]["total"] == 122 and len(view["items"]["items"]) == 122
    research = next(item for item in view["items"]["items"] if item["id"] == "t-research")
    assert research["project_id"] == "w-demo"
    assert research["deadline"]["event_id"] == "e-start" and research["deadline"]["offset"] == 10
