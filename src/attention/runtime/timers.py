"""Timers enqueue durable events; they never call a model directly."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import re
from uuid import uuid4
from zoneinfo import ZoneInfo

from attention.contracts import ActorContext, RuntimeEvent
from attention.runtime.store import encode

UTC = timezone.utc


class TimerService:
    def __init__(self, store, clock):
        self.store, self.clock = store, clock

    @staticmethod
    def _recurrence(value):
        if value is None:
            return None
        if value.get("kind") == "interval" and type(value.get("seconds")) is int and value["seconds"] > 0:
            return value
        if value.get("kind") == "daily" and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value.get("time", "")):
            ZoneInfo(value["timezone"])
            return value
        raise ValueError("Invalid timer recurrence")

    def schedule(self, goal_id: str, due_at: datetime, purpose: str, dedupe_key: str, recurrence: dict | None = None) -> str:
        if due_at.utcoffset() is None or not goal_id or not purpose or not dedupe_key:
            raise ValueError("Timer requires aware time, goal, purpose and key")
        recurrence = self._recurrence(recurrence)
        due = due_at.astimezone(UTC).isoformat()
        body = encode(recurrence) if recurrence else None
        with self.store.transaction() as connection:
            existing = connection.execute("SELECT * FROM timers WHERE dedupe_key=?", (dedupe_key,)).fetchone()
            if existing:
                if existing["goal_id"] != goal_id or existing["purpose"] != purpose or existing["recurrence_json"] != body:
                    raise ValueError("Timer key has conflicting meaning")
                return existing["timer_id"]
            ident = str(uuid4())
            connection.execute("INSERT INTO timers(timer_id,goal_id,due_at,purpose,dedupe_key,recurrence_json) VALUES (?,?,?,?,?,?)",
                               (ident, goal_id, due, purpose, dedupe_key, body))
            return ident

    @staticmethod
    def _next_due(due: datetime, now: datetime, recurrence: dict) -> datetime:
        if recurrence["kind"] == "interval":
            seconds = recurrence["seconds"]
            steps = int((now - due).total_seconds() // seconds) + 1
            return due + timedelta(seconds=max(1, steps) * seconds)
        zone = ZoneInfo(recurrence["timezone"])
        hour, minute = map(int, recurrence["time"].split(":"))
        day = now.astimezone(zone).date()
        candidate = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone)
        candidate = candidate.astimezone(UTC).astimezone(zone)
        if candidate.astimezone(UTC) <= now:
            day += timedelta(days=1)
            candidate = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone)
            candidate = candidate.astimezone(UTC).astimezone(zone)
        return candidate.astimezone(UTC)

    def enqueue_due(self) -> list[str]:
        now = self.clock.now().astimezone(UTC)
        created = []
        with self.store.transaction() as connection:
            rows = connection.execute("SELECT * FROM timers WHERE state='pending' AND due_at<=? ORDER BY due_at", (now.isoformat(),)).fetchall()
            for row in rows:
                event = RuntimeEvent(event_id=str(uuid4()), source="timer", source_key=f"timer:{row['timer_id']}:{row['due_at']}",
                                     kind="timer.due", goal_id=row["goal_id"], payload={"timer_id": row["timer_id"], "purpose": row["purpose"]},
                                     created_at=now)
                ident = self.store.ingest(event, ActorContext(kind="host", actor_id="scheduler", run_id=None))
                recurrence = json.loads(row["recurrence_json"]) if row["recurrence_json"] else None
                if recurrence:
                    next_due = self._next_due(datetime.fromisoformat(row["due_at"]), now, recurrence)
                    connection.execute("UPDATE timers SET due_at=?,last_fired_at=? WHERE timer_id=?",
                                       (next_due.isoformat(), now.isoformat(), row["timer_id"]))
                else:
                    connection.execute("UPDATE timers SET state='consumed',last_fired_at=? WHERE timer_id=?", (now.isoformat(), row["timer_id"]))
                created.append(ident)
        return created
