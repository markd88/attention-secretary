"""Persisted routine-check policy. Never suppresses user input or execution reports."""
from datetime import datetime, timedelta, timezone
import json
from typing import Literal
from uuid import uuid4
from zoneinfo import ZoneInfo
from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from attention.contracts import ActorContext, RuntimeEvent
from attention.runtime.store import encode


class ScheduleConfig(BaseModel):
    model_config=ConfigDict(extra="forbid",frozen=True)
    # User 2026-12-10: every 30 minutes around the clock was too often. Daytime only by default: morning_time, then
    # every interval_hours until day_end. "ordinary" (the old 30-minute timer) is kept for tests and older data.
    mode:Literal["ordinary","saver"]="saver"
    timezone:str|None=None
    day_start:str=Field(default="08:00",pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    day_end:str=Field(default="22:00",pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    morning_time:str=Field(default="09:00",pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    interval_hours:StrictInt=Field(default=3,ge=1,le=12)

    @model_validator(mode="after")
    def valid(self):
        try:
            if self.timezone is not None:ZoneInfo(self.timezone)
        except Exception:raise ValueError("Unknown inspection timezone") from None
        if not self.day_start<=self.morning_time<self.day_end:raise ValueError("Morning must be inside an ordered daytime window")
        return self


class InspectionSchedule:
    def __init__(self,store,clock):self.store,self.clock=store,clock

    def config(self):
        with self.store.transaction() as db:row=db.execute("SELECT value_json FROM settings WHERE key='inspection_config'").fetchone()
        return ScheduleConfig.model_validate_json(row[0]) if row else ScheduleConfig()

    def configure(self,config):
        from attention.goals.secretary import PERIODIC_KEY,PERIODIC_PURPOSE,PERIODIC_SECONDS
        with self.store.transaction() as db:
            prior=self.config()
            db.execute("INSERT INTO settings VALUES ('inspection_config',?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",(config.model_dump_json(),))
            if config.mode=="saver":
                db.execute("UPDATE timers SET state='cancelled' WHERE dedupe_key=?",(PERIODIC_KEY,))
                # Suppress only unclaimed routine checks; never alter claimed delivery/user work.
                db.execute("UPDATE inbox_events SET state='ignored' WHERE source='timer' AND state='pending' AND json_extract(payload_json,'$.purpose')=?",(PERIODIC_PURPOSE,))
            elif prior.mode!="ordinary":
                db.execute("UPDATE timers SET state='pending',due_at=? WHERE dedupe_key=?",((self.clock.now()+timedelta(seconds=PERIODIC_SECONDS)).isoformat(),PERIODIC_KEY))
        return config

    def reconcile(self):
        if self.config().mode=="saver":
            from attention.goals.secretary import PERIODIC_KEY
            with self.store.transaction() as db:
                db.execute("UPDATE timers SET state='cancelled' WHERE dedupe_key=?",(PERIODIC_KEY,))
                # A new install, or the first start after the daytime schedule became the default: count the slot we are
                # in as done, so the first check comes at the next slot instead of the moment Attention starts.
                if db.execute("SELECT 1 FROM settings WHERE key='inspection_last_slot'").fetchone() is None:
                    key=self._slot_key(self.config())
                    if key:db.execute("INSERT INTO settings VALUES ('inspection_last_slot',?)",(encode({"key":key,"fired_at":self.clock.now().isoformat()}),))

    def _zone(self,config):
        if config.timezone:return ZoneInfo(config.timezone)
        from pathlib import Path
        resolved=str(Path('/etc/localtime').resolve())
        name=resolved.split('zoneinfo/',1)[1] if 'zoneinfo/' in resolved else None
        return ZoneInfo(name) if name else self.clock.now().astimezone().tzinfo

    def _slot_key(self,config):
        """The daytime slot now falls in, or None outside the daytime (night, or before the morning check)."""
        local=self.clock.now().astimezone(self._zone(config))
        if not config.day_start<=local.strftime("%H:%M")<config.day_end:return None
        hour,minute=map(int,config.morning_time.split(":"))
        first=datetime(local.year,local.month,local.day,hour,minute,tzinfo=local.tzinfo)
        if local<first:return None
        elapsed=(local.replace(tzinfo=None)-first.replace(tzinfo=None)).total_seconds()
        return f"{config.timezone}:{local.date()}:{config.morning_time}:{int(elapsed//(config.interval_hours*3600))}"

    def enqueue_due(self):
        config=self.config()
        if config.mode!="saver":return []
        local=self.clock.now().astimezone(self._zone(config))
        clock=local.strftime("%H:%M")
        if not config.day_start<=clock<config.day_end:
            from attention.goals.secretary import PERIODIC_PURPOSE
            with self.store.transaction() as db:
                db.execute("UPDATE inbox_events SET state='ignored' WHERE source='timer' AND state='pending' AND json_extract(payload_json,'$.purpose')=?",(PERIODIC_PURPOSE,))
            return []
        hour,minute=map(int,config.morning_time.split(":"))
        first=datetime(local.year,local.month,local.day,hour,minute,tzinfo=local.tzinfo)
        if local<first:
            from attention.goals.secretary import PERIODIC_PURPOSE
            with self.store.transaction() as db:
                db.execute("UPDATE inbox_events SET state='ignored' WHERE source='timer' AND state='pending' AND json_extract(payload_json,'$.purpose')=?",(PERIODIC_PURPOSE,))
            return []
        # Wall-clock slots produce one morning and spaced daytime checks. Latest only
        # after sleep; a repeated autumn hour uses the same local slot key.
        elapsed=(local.replace(tzinfo=None)-first.replace(tzinfo=None)).total_seconds()
        slot=int(elapsed//(config.interval_hours*3600))
        key=f"{config.timezone}:{local.date()}:{config.morning_time}:{slot}"
        from attention.goals.secretary import PERIODIC_PURPOSE
        with self.store.transaction() as db:
            row=db.execute("SELECT value_json FROM settings WHERE key='inspection_last_slot'").fetchone()
            if row and json.loads(row[0]).get("key")==key:return []
            if db.execute("SELECT 1 FROM inbox_events WHERE source='timer' AND source_key=?",("inspection:"+key,)).fetchone():return []
            # Merge any queued routine wake after a long gap or settings change.
            db.execute("UPDATE inbox_events SET state='ignored' WHERE source='timer' AND state='pending' AND json_extract(payload_json,'$.purpose')=?",(PERIODIC_PURPOSE,))
            event=RuntimeEvent(event_id=str(uuid4()),source="timer",source_key="inspection:"+key,
                kind="timer.due",goal_id="__office__",created_at=self.clock.now(),
                payload={"purpose":PERIODIC_PURPOSE,"inspection_mode":"saver","morning":slot==0,"slot":key})
            ident=self.store.ingest(event,ActorContext(kind="host",actor_id="inspection-scheduler"))
            db.execute("INSERT INTO settings VALUES ('inspection_last_slot',?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",(encode({"key":key,"fired_at":self.clock.now().isoformat()}),))
            return [ident]
