from datetime import timedelta
from types import SimpleNamespace
import asyncio
import pytest
from attention.contracts import ActorContext,RuntimeSettings
from attention.daemon import build_host,step
from attention.followups import FollowUps
from attention.runtime.inbox import Inbox

USER=ActorContext(kind="user",actor_id="ui")


def setup(case):
    host=build_host(case.paths,RuntimeSettings());host.clock=case.clock
    ref=Inbox(host.store).receive_user_message("synthetic follow-up",USER)
    item=host.ledger.create_item({"title":"Follow this","stage":"planned"},USER,[ref])
    return host,FollowUps(host),item,ref


def test_durable_followup_coalesces_sleep_and_repeat(case):
    host,service,item,ref=setup(case)
    try:
        due=case.clock.now()+timedelta(hours=1)
        saved=service.set(item["id"],due,"Check the draft",USER)
        assert service.set(item["id"],due,"Check the draft",USER)["followup_id"]==saved["followup_id"]
        assert service.enqueue_due()==[]
        case.clock.advance(10*86400)
        ids=FollowUps(host).enqueue_due()
        assert len(ids)==1 and service.enqueue_due()==[]
        event=next(e for e in host.store.pending() if e.event_id==ids[0])
        assert event.kind=="internal.followup.due" and event.source=="timer"
        assert "not user" in event.payload["authority"]
        assert service.get(item["id"])["state"]=="fired"
        with host.store.transaction() as db:assert db.execute("SELECT COUNT(*) FROM task_grants").fetchone()[0]==0
    finally:host.store.close()


def test_edit_cancel_and_closed_item_clear_only_unclaimed_followup(case):
    host,service,item,ref=setup(case)
    try:
        old=service.set(item["id"],case.clock.now()+timedelta(seconds=1),"Old",USER)
        case.clock.advance(2);service.enqueue_due()
        new=service.set(item["id"],case.clock.now()+timedelta(hours=1),"New",USER)
        assert old["followup_id"]!=new["followup_id"]
        assert not any(e.kind=="internal.followup.due" for e in host.store.pending())
        assert ref in [e.event_id for e in host.store.pending()]
        service.cancel(item["id"],USER);case.clock.advance(3601)
        assert service.enqueue_due()==[]
        service.set(item["id"],case.clock.now()+timedelta(seconds=1),"Closing",USER)
        current=host.ledger.item(item["id"])
        host.ledger.update_item(item["id"],{"stage":"completed"},current["revision"],USER,[ref])
        case.clock.advance(2)
        assert service.enqueue_due()==[] and service.get(item["id"])["state"]=="cancelled"
        with pytest.raises(ValueError):service.set(item["id"],case.clock.now()+timedelta(hours=1),"No",USER)
    finally:host.store.close()


def test_followup_rejects_worker_naive_and_bad_time(case):
    host,service,item,ref=setup(case)
    try:
        with pytest.raises(PermissionError):service.set(item["id"],case.clock.now()+timedelta(hours=1),"No",ActorContext(kind="worker",actor_id="worker"))
        for when in (case.clock.now(),case.clock.now().replace(tzinfo=None),case.clock.now()+timedelta(days=400)):
            with pytest.raises(ValueError):service.set(item["id"],when,"No",USER)
        with pytest.raises(ValueError):service.set(item["id"],case.clock.now()+timedelta(hours=1),"   ",USER)
        assert service.get(item["id"]) is None
    finally:host.store.close()


def test_followup_api_is_user_origin_only_and_visible_in_item(case):
    from fastapi.testclient import TestClient
    from attention.api.routes import create_app
    host,service,item,ref=setup(case)
    app=create_app(host,case.paths,RuntimeSettings());origin="http://127.0.0.1:8765";app.state.auth.bind_origin(origin)
    headers={"Authorization":"Bearer "+app.state.auth.ui_token,"Origin":origin}
    route=f"/v1/items/{item['id']}/followup"
    body={"due_at":(case.clock.now()+timedelta(hours=1)).isoformat(),"purpose":"Review draft"}
    try:
        with TestClient(app,base_url=origin) as client:
            assert client.post(route,json=body).status_code==401
            assert client.post(route,headers={"Authorization":headers["Authorization"]},json=body).status_code==403
            assert client.post(route,headers=headers,json=body).status_code==200
            detail=client.get(f"/v1/items/{item['id']}",headers=headers).json()
            assert detail["followup"]["purpose"]=="Review draft"
            assert client.post(route,headers=headers,json={**body,"due_at":"2026-11-25T12:00:00"}).status_code==422
            assert client.post(route+"/cancel",headers=headers,json={}).json()["state"]=="cancelled"
    finally:host.store.close()


def test_active_secretary_can_set_followup_but_workers_are_denied(case):
    from attention.contracts import RunContext
    host,service,item,ref=setup(case)
    try:
        host._ensure_secretary()
        context=RunContext(run_id="followup-main",goal_id="__office__",actor_id="secretary",role="main",grant_id="__office__",fence=1)
        with host.store.transaction() as db:
            db.execute("INSERT INTO runs(run_id,goal_id,role,grant_id,fence,state,profile_id,cwd) VALUES ('followup-main','__office__','main','__office__',1,'running','fixture',?)",(str(case.root),))
        result=asyncio.run(host.dispatcher.call(context,"set_internal_followup",{"item_id":item["id"],"due_at":(case.clock.now()+timedelta(hours=1)).isoformat(),"purpose":"Review"}))
        assert result["status"]=="ok"
        worker=context.model_copy(update={"role":"worker"})
        denied=asyncio.run(host.dispatcher.call(worker,"set_internal_followup",{"item_id":item["id"],"due_at":(case.clock.now()+timedelta(hours=1)).isoformat(),"purpose":"No"}))
        assert denied["status"]=="denied"
        with host.store.transaction() as db:db.execute("UPDATE runs SET state='stopped' WHERE run_id='followup-main'")
        assert asyncio.run(host.dispatcher.call(context,"cancel_internal_followup",{"item_id":item["id"]}))["status"]=="denied"
    finally:host.store.close()


def test_offline_loop_records_internal_followup_without_starting_model(case):
    host,service,item,ref=setup(case)
    try:
        service.set(item["id"],case.clock.now()+timedelta(seconds=1),"Check",USER)
        case.clock.advance(2)
        asyncio.run(step(host,SimpleNamespace(state=SimpleNamespace(model_execution_enabled=False))))
        assert any(e.kind=="internal.followup.due" for e in host.store.pending())
        assert host.terminals.terminals=={}
    finally:host.store.close()
