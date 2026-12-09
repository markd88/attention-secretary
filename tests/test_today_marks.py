"""Today's list: every entry comes from an item; the user marks it done, in progress or not today, per 4 a.m. day."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
import pytest

from attention.api.routes import create_app
from attention.contracts import ActorContext, RunContext, RuntimeSettings
from attention.daemon import build_host
from attention.runtime.inbox import Inbox
from attention.today import TodayMarks, day_key

USER = ActorContext(kind="user", actor_id="ui")


def test_a_day_starts_at_four_in_the_morning():
    local = datetime(2026, 11, 26, 3, 59).astimezone()
    assert day_key(local) == "2026-11-25"                     # still yesterday at 3:59
    assert day_key(local + timedelta(minutes=1)) == "2026-11-26"


@pytest.fixture
def office(case):
    host = build_host(case.paths, RuntimeSettings())
    app = create_app(host, case.paths, RuntimeSettings())
    origin = "http://127.0.0.1:8765"
    app.state.auth.bind_origin(origin)
    client = TestClient(app, base_url=origin)
    client.headers.update({"Authorization": "Bearer " + app.state.auth.ui_token, "Origin": origin})
    ref = Inbox(host.store).receive_user_message("整理话费票据", USER)
    item = host.ledger.create_item({"title": "整理话费票据", "stage": "in_progress"}, USER, [ref])
    yield host, client, item
    host.store.close()


def feedback(host):
    with host.store.transaction() as connection:
        return [json.loads(r[0]) for r in connection.execute("SELECT payload_json FROM inbox_events WHERE kind='user.feedback' ORDER BY rowid")]


def test_done_completes_the_item_and_undo_reopens_it(office):
    host, client, item = office
    body = {"item_id": item["id"], "text": "整理话费票据，准备报销"}
    assert client.post("/v1/home/today", json={**body, "state": "done"}).json()["marks"][item["id"]]["state"] == "done"
    assert host.ledger.item(item["id"])["stage"] == "completed"
    assert client.post("/v1/home/today", json={**body, "state": "clear"}).json()["marks"] == {}
    assert host.ledger.item(item["id"])["stage"] == "in_progress"   # back as it was


def test_restoring_a_done_item_takes_its_check_off_todays_list(office):
    """User feedback 2026-12-09: done on Today, then 恢复 on the 已完成 page, and Today still showed it done."""
    host, client, item = office
    body = {"item_id": item["id"], "text": "整理话费票据"}
    client.post("/v1/home/today", json={**body, "state": "done"})
    done = host.ledger.item(item["id"])
    assert client.post(f"/v1/items/{item['id']}/restore", json={"expected_revision": done["revision"]}).status_code == 200
    assert host.ledger.item(item["id"])["stage"] == "in_progress"
    assert item["id"] not in client.get("/v1/secretary").json()["today_marks"]


def test_undoing_on_today_reopens_an_item_done_anywhere(office):
    """Done from its details (no mark on Today): Today shows it done, and undoing there is the same as 恢复."""
    host, client, item = office
    ref = Inbox(host.store).receive_user_message("做完了", USER)
    host.ledger.update_item(item["id"], {"stage": "completed"}, item["revision"], USER, [ref])
    client.post("/v1/home/today", json={"item_id": item["id"], "text": "整理话费票据", "state": "clear"})
    assert host.ledger.item(item["id"])["stage"] == "in_progress"   # back as it was before it was done
    assert feedback(host)[-1]["verdict"] == "undo"


def test_progress_and_not_today_reach_the_secretary_and_show_on_home(office):
    host, client, item = office
    body = {"item_id": item["id"], "text": "整理话费票据，准备报销"}
    client.post("/v1/home/today", json={**body, "state": "progress", "note": "票据找齐了，还差填表"})
    assert feedback(host)[-1] == {"verdict": "progress", "item_id": item["id"], "text": body["text"], "note": "票据找齐了，还差填表"}
    assert client.get("/v1/secretary").json()["today_marks"][item["id"]]["note"] == "票据找齐了，还差填表"
    client.post("/v1/home/today", json={**body, "state": "skip"})
    assert feedback(host)[-1]["verdict"] == "not_today"
    assert host.ledger.item(item["id"])["stage"] == "in_progress"   # skipping changes nothing about the item


def test_marks_belong_to_their_day(office):
    host, client, item = office
    TodayMarks(host.store, host.clock).mark(item["id"], "skip")
    with host.store.transaction() as connection:   # as if written yesterday
        connection.execute("UPDATE settings SET value_json=json_set(value_json,'$.day','2000-01-01') WHERE key='today_marks'")
    assert TodayMarks(host.store, host.clock).current() == {}


def test_the_new_day_is_announced_once(office):
    host, client, item = office
    marks = TodayMarks(host.store, host.clock)
    assert marks.announce_new_day() == day_key(host.clock.now())
    assert marks.announce_new_day() is None


def test_todays_list_only_takes_open_items(case):
    host = build_host(case.paths, RuntimeSettings())
    try:
        ref = Inbox(host.store).receive_user_message("x", USER)
        open_item = host.ledger.create_item({"title": "整理话费票据"}, USER, [ref])
        done_item = host.ledger.create_item({"title": "已完成的事", "stage": "completed"}, USER, [ref])
        context = RunContext(goal_id="__office__", run_id="r", actor_id="main", role="main", grant_id="__office__", fence=1)
        with pytest.raises(ValueError, match="item_id"):
            host._publish_home(context, [{"text": "带伞"}], [])
        with pytest.raises(ValueError, match="open items"):
            host._publish_home(context, [{"text": "已完成的事", "item_id": done_item["id"]}], [])
        assert host._publish_home(context, [{"text": "整理话费票据", "item_id": open_item["id"]}], [])["published"]
    finally:
        host.store.close()


def test_todays_list_can_be_just_items(case):
    """The home page shows each item's own title and next step, so the secretary may publish item ids only."""
    host = build_host(case.paths, RuntimeSettings())
    try:
        ref = Inbox(host.store).receive_user_message("x", USER)
        item = host.ledger.create_item({"title": "研究 System Design 训练方法", "next_action": "推进一小步：选一道题做练习"}, USER, [ref])
        context = RunContext(goal_id="__office__", run_id="r", actor_id="main", role="main", grant_id="__office__", fence=1)
        assert host._publish_home(context, [{"item_id": item["id"]}], [])["published"]
    finally:
        host.store.close()


def test_the_secretary_is_asked_once_in_the_evening_about_partly_done_items(office):
    host, client, item = office
    marks = TodayMarks(host.store, host.clock)
    evening = datetime.now().astimezone().replace(hour=19, minute=0)
    morning = evening.replace(hour=10)
    host.clock.now = lambda: morning                      # same 4 a.m. day as the evening below, whenever this runs
    marks.mark(item["id"], "progress", text="整理话费票据")
    assert marks.evening_followup() == []                 # not yet: the user may still come and say
    host.clock.now = lambda: evening
    assert marks.evening_followup() == ["整理话费票据"]
    assert marks.evening_followup() == []                 # once per day
