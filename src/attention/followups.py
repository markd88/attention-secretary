"""One durable internal follow-up per item. Never a grant for external actions."""
from datetime import datetime, timezone
import json
from uuid import uuid4
from pydantic import BaseModel, ConfigDict, Field, model_validator

from attention.contracts import ActorContext, RuntimeEvent
from attention.runtime.store import encode

CLOSED={"completed","cancelled"}


class FollowUpInput(BaseModel):
    model_config=ConfigDict(extra="forbid")
    due_at:datetime
    purpose:str=Field(min_length=1,max_length=1000)

    @model_validator(mode="after")
    def valid(self):
        if self.due_at.utcoffset() is None:raise ValueError("Follow-up needs a timezone-aware time")
        if not self.purpose.strip():raise ValueError("Follow-up needs a purpose")
        return self


class FollowUps:
    def __init__(self,host):self.host=host

    @staticmethod
    def _key(item_id):return "internal_followup:"+item_id

    def _actor(self,actor):
        if actor.kind not in {"user","main"}:raise PermissionError("Only the user or active secretary may set internal follow-ups")
        self.host.ledger._actor(actor)

    def get(self,item_id):
        self.host.ledger.item(item_id)
        with self.host.store.transaction() as db:
            row=db.execute("SELECT value_json FROM settings WHERE key=?",(self._key(item_id),)).fetchone()
        return json.loads(row[0]) if row else None

    def _save(self,db,item_id,body):
        db.execute("INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",(self._key(item_id),encode(body)))

    @staticmethod
    def forget(db,item_id):
        """The item is deleted: its follow-up and any reminder still waiting go, inside the caller's transaction."""
        row=db.execute("SELECT value_json FROM settings WHERE key=?",(FollowUps._key(item_id),)).fetchone()
        if row:FollowUps._clear_pending(db,json.loads(row[0])["followup_id"])
        db.execute("DELETE FROM settings WHERE key=?",(FollowUps._key(item_id),))

    @staticmethod
    def _clear_pending(db,ident):
        db.execute("UPDATE inbox_events SET state='ignored' WHERE source='timer' AND kind='internal.followup.due' AND state='pending' AND json_extract(payload_json,'$.followup_id')=?",(ident,))

    def set(self,item_id,due_at,purpose,actor):
        self._actor(actor)
        data=FollowUpInput(due_at=due_at,purpose=purpose)
        now=self.host.clock.now()
        if data.due_at<=now or (data.due_at-now).days>366:raise ValueError("Follow-up must be in the future, within one year")
        with self.host.store.transaction() as db:
            item=self.host.ledger.item(item_id)
            if item["archived"] or item["stage"] in CLOSED or item.get("capture_only"):raise ValueError("Item is no longer eligible for follow-up")
            prior=self.get(item_id)
            normalized=data.due_at.astimezone(timezone.utc).isoformat()
            if prior and prior["state"]=="pending" and prior["due_at"]==normalized and prior["purpose"]==data.purpose.strip():return prior
            if prior:self._clear_pending(db,prior["followup_id"])
            body={"followup_id":str(uuid4()),"item_id":item_id,"due_at":normalized,"purpose":data.purpose.strip(),
                  "state":"pending","updated_at":now.isoformat(),"created_by":actor.kind,"authority":"internal_only_not_external_authorization"}
            self._save(db,item_id,body)
            return body

    def cancel(self,item_id,actor):
        self._actor(actor)
        with self.host.store.transaction() as db:
            prior=self.get(item_id)
            if not prior:return {"cancelled":True}
            self._clear_pending(db,prior["followup_id"])
            prior.update(state="cancelled",updated_at=self.host.clock.now().isoformat())
            self._save(db,item_id,prior)
            return prior

    def enqueue_due(self):
        now=self.host.clock.now();created=[]
        with self.host.store.transaction() as db:
            rows=db.execute("SELECT key,value_json FROM settings WHERE key LIKE 'internal_followup:%'").fetchall()
            for row in rows:
                body=json.loads(row["value_json"])
                if body["state"] not in {"pending","fired"}:continue
                try:item=self.host.ledger.item(body["item_id"])
                except ValueError:item=None
                if not item or item["archived"] or item["stage"] in CLOSED or item.get("capture_only"):
                    self._clear_pending(db,body["followup_id"])
                    body.update(state="cancelled",updated_at=now.isoformat());self._save(db,body["item_id"],body);continue
                if body["state"]=="fired" or datetime.fromisoformat(body["due_at"])>now:continue
                event=RuntimeEvent(event_id=str(uuid4()),source="timer",source_key="followup:"+body["followup_id"],kind="internal.followup.due",goal_id="__office__",
                    created_at=now,payload={"followup_id":body["followup_id"],"item_id":body["item_id"],"purpose":body["purpose"],"due_at":body["due_at"],
                    "authority":"Internal follow-up only; not user input or permission to send, pay, commit or publish."})
                ident=self.host.store.ingest(event,ActorContext(kind="host",actor_id="internal-followup"))
                body.update(state="fired",fired_at=now.isoformat());self._save(db,body["item_id"],body);created.append(ident)
        return created
