"""Read-only inspection facts, not priorities, user intent, tool access or approval."""
from __future__ import annotations

from datetime import date, datetime, timedelta
import json
from zoneinfo import ZoneInfo

from attention.runtime.store import encode

CLOSED={"completed","cancelled","accepted"}


def resolve_deadline(value,events):
    result={"on":None,"estimate_on":None,"strength":"unknown","basis":"not_recorded"}
    if not isinstance(value,dict):return result
    result["strength"]=value.get("strength","unknown")
    try:
        if value.get("kind")=="fixed":
            result.update(on=date.fromisoformat(value["on"]).isoformat(),basis="fixed")
            return result
        if value.get("kind")!="relative":return result
        event=events.get(value.get("event_id"))
        offset=value.get("offset")
        if not event or type(offset) is not int or abs(offset)>10000:return result
        actual=event.get("occurred_on")
        planned=event.get("planned") or {}
        anchor=actual or planned.get("end") or planned.get("start")
        if not anchor:return result
        day=date.fromisoformat(anchor)
        if value.get("unit")=="calendar_days":day+=timedelta(days=offset)
        elif value.get("unit")=="business_days":
            direction=1 if offset>=0 else -1
            for _ in range(abs(offset)):
                day+=timedelta(days=direction)
                while day.weekday()>=5:day+=timedelta(days=direction)
            result["business_calendar"]="weekdays_only_no_holidays"
        else:return result
        result["on" if actual else "estimate_on"]=day.isoformat()
        result["basis"]="actual_event" if actual else "planned_event_estimate"
    except (ValueError,TypeError,KeyError,OverflowError):pass
    return result


class InspectionSnapshot:
    def __init__(self,host):self.host=host

    def build(self,since_cursor=0):
        now=self.host.clock.now()
        settings=self.host.supervisor.quota.settings
        zone=ZoneInfo(settings.timezone) if settings.timezone else now.astimezone().tzinfo
        local=now.astimezone(zone)
        candidates=[];changed=[];counts={"open_items":0,"near_deadline":0,"stale_items":0,"executions":0}
        with self.host.store.transaction() as db:
            events={row["id"]:json.loads(row["body_json"]) for row in db.execute("SELECT id,body_json FROM business_records WHERE collection='events' AND archived=0")}
            cursor=db.execute("SELECT COALESCE(MAX(rowid),0) FROM business_events").fetchone()[0]
            changed=[row[0] for row in db.execute("SELECT DISTINCT record_id FROM business_events WHERE rowid>? ORDER BY record_id LIMIT 100",(since_cursor,))] if since_cursor else []
            changed_total=db.execute("SELECT COUNT(DISTINCT record_id) FROM business_events WHERE rowid>?",(since_cursor,)).fetchone()[0] if since_cursor else 0
            rows=db.execute("SELECT id FROM business_records WHERE collection='items' AND archived=0 ORDER BY id").fetchall()
            for row in rows:
                item=self.host.ledger.item(row[0])
                if item["stage"] in CLOSED or item.get("capture_only"):continue
                counts["open_items"]+=1
                deadline=resolve_deadline(item.get("deadline"),events)
                due=deadline["on"] or deadline["estimate_on"]
                remaining=(date.fromisoformat(due)-local.date()).days if due else None
                progress=db.execute("SELECT MAX(created_at) FROM business_events WHERE record_id=? AND kind NOT IN ('execution.turn_completed','execution.started')",(item["id"],)).fetchone()[0]
                progress=progress or item["created_at"]
                stale_days=max(0,int((now-datetime.fromisoformat(progress)).total_seconds()//86400))
                near=remaining is not None and remaining<=3
                stale=stale_days>=3
                counts["near_deadline"]+=int(near);counts["stale_items"]+=int(stale)
                fact={"item_id":item["id"],"title":item["title"][:100],"stage":item["stage"],"revision":item["revision"],
                      "deadline":deadline,"remaining_days":remaining,"last_progress_at":progress,"stale_days":stale_days}
                candidates.append(((0 if near else 1 if stale else 2,remaining if near else -stale_days,item["id"]),fact))
        candidates.sort(key=lambda x:x[0])
        items=[fact for _,fact in candidates[:40]]
        executions=[]
        active=self.host.terminals.terminals
        for execution in self.host.executions.iter_all():
            if execution["state"] in {"stopped","accepted"}:continue
            counts["executions"]+=1
            terminal=active.get(execution["execution_id"])
            liveness="live" if terminal is not None and terminal.alive() else "unknown"
            if len(executions)<30:
                executions.append({"execution_id":execution["execution_id"],"item_id":execution["item_id"],"state":execution["state"],
                                   "last_report_at":execution["last_report_at"],"liveness":liveness})
        result={"schema":1,"generated_at":now.isoformat(),"local_time":local.isoformat(),"timezone":str(zone),
                "cursor":cursor,"since_cursor":since_cursor,"changed_items":changed,"changed_items_total":changed_total,"omitted_changed_items":max(0,changed_total-len(changed)),"counts":counts,"items":items,
                "omitted_items":len(candidates)-len(items),"executions":executions,"omitted_executions":counts["executions"]-len(executions),
                "authority":"Host facts only, not user authorization. Fetch omitted details in paged tools; unknown liveness is not failure."}
        while len(encode(result).encode())>30000:
            if result["items"]:result["items"].pop();result["omitted_items"]+=1
            elif result["executions"]:result["executions"].pop();result["omitted_executions"]+=1
            else:break
        return result
