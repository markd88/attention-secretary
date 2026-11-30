"""Inspection facts are read-only, bounded and never confer user authorization."""
from datetime import datetime, timedelta, timezone
import json

from attention.contracts import ActorContext, RuntimeSettings
from attention.daemon import build_host
from attention.runtime.inbox import Inbox
from attention.inspection import InspectionSnapshot, resolve_deadline


USER=ActorContext(kind="user",actor_id="test")


def test_deadline_resolution_keeps_estimates_separate_and_business_day_rule_explicit():
    events={"actual":{"occurred_on":"2026-11-20","planned":None},
            "planned":{"occurred_on":None,"planned":{"start":"2026-11-20","end":"2026-11-20"}}}
    assert resolve_deadline({"kind":"fixed","on":"2026-11-23","strength":"inferred","rule":"estimate"},events)["strength"]=="inferred"
    result=resolve_deadline({"kind":"relative","event_id":"actual","offset":1,"unit":"business_days","strength":"hard"},events)
    assert result["on"]=="2026-11-23" and result["business_calendar"]=="weekdays_only_no_holidays"
    result=resolve_deadline({"kind":"relative","event_id":"planned","offset":3,"unit":"calendar_days","strength":"hard"},events)
    assert result["on"] is None and result["estimate_on"]=="2026-11-23"
    for value in (None,{}, {"kind":"relative","event_id":"missing","offset":1,"unit":"calendar_days"},
                  {"kind":"relative","event_id":"actual","offset":99999999,"unit":"business_days"}):
        assert resolve_deadline(value,events)["on"] is None


def test_snapshot_scans_all_items_but_only_sends_bounded_related_facts(case):
    host=build_host(case.paths,RuntimeSettings())
    now=host.clock.now();ref=Inbox(host.store).receive_user_message("synthetic batch",USER)
    try:
        created=[]
        for n in range(205):created.append(host.ledger.create_item({"title":f"item {n}","summary":"SECRET-SUMMARY", "stage":"planned"},USER,[ref]))
        # Give an old item beyond the first UI page a genuinely near deadline.
        target=created[0]
        deadline={"kind":"fixed","on":(now+timedelta(days=1)).date().isoformat(),"strength":"hard"}
        host.ledger.update_item(target["id"],{"deadline":deadline},target["revision"],USER,[ref])
        snapshot=InspectionSnapshot(host).build()
        assert snapshot["counts"]["open_items"]==205
        assert any(row["item_id"]==target["id"] for row in snapshot["items"])
        assert snapshot["omitted_items"]>0 and len(snapshot["items"])<=40
        text=json.dumps(snapshot)
        assert "SECRET-SUMMARY" not in text and "project_dir" not in text and "authoriz" in text
        assert len(text.encode())<=30000
        cursor=snapshot["cursor"]
        delta=InspectionSnapshot(host).build(since_cursor=cursor)
        assert delta["changed_items"]==[]
        updated=host.ledger.item(target["id"])
        host.ledger.update_item(target["id"],{"next_action":"synthetic changed action"},updated["revision"],USER,[ref])
        delta=InspectionSnapshot(host).build(since_cursor=cursor)
        assert target["id"] in delta["changed_items"]
    finally:host.store.close()


def test_heartbeat_does_not_reset_meaningful_progress_age(case):
    host=build_host(case.paths,RuntimeSettings())
    ref=Inbox(host.store).receive_user_message("synthetic",USER)
    try:
        item=host.ledger.create_item({"title":"silent work","stage":"in_progress"},USER,[ref])
        execution=host.executions.create(item["id"],"work","outcome",USER,mode="external")
        old=(host.clock.now()-timedelta(days=5)).isoformat()
        with host.store.transaction() as db:
            db.execute("UPDATE business_records SET created_at=?,updated_at=? WHERE id=?",(old,old,item["id"]))
            db.execute("UPDATE business_events SET created_at=? WHERE record_id=?",(old,item["id"]))
        host.executions.receive(execution["execution_id"],{"event_key":"heartbeat","sequence":1,"kind":"turn_completed","summary":"turn ended","occurred_at":host.clock.now().isoformat()})
        snapshot=InspectionSnapshot(host).build()
        record=next(row for row in snapshot["items"] if row["item_id"]==item["id"])
        assert record["stale_days"]>=5
        assert snapshot["executions"][0]["state"]=="idle"
        assert snapshot["executions"][0]["liveness"]=="unknown"
    finally:host.store.close()
