"""Today's list: what the user did with each entry today (done, made progress, not today).

A day starts at 4:00 in the computer's local time, so working past midnight still counts as the same day.
Marks belong to that day and clear themselves when the next day starts.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from attention.runtime.store import encode

DAY_STARTS_AT_HOUR = 4
MARKS_KEY = "today_marks"
ANNOUNCED_KEY = "today_announced_day"
EVENING_KEY = "today_evening_asked"
EVENING_HOUR = 18  # the secretary asks once about partly done items at the first check from 18:00
STATES = {"done", "progress", "skip", "back"}   # back: put back on today's list after 今天不做


def day_key(now: datetime) -> str:
    """The calendar day this moment belongs to, with days starting at 4:00 local time."""
    return (now.astimezone() - timedelta(hours=DAY_STARTS_AT_HOUR)).date().isoformat()


class TodayMarks:
    def __init__(self, store, clock):
        self.store, self.clock = store, clock

    def current(self) -> dict:
        """{item_id: {"state", "note", "text", "previous_stage", "at"}} for today; an earlier day's marks read as empty."""
        with self.store.transaction() as connection:
            row = connection.execute("SELECT value_json FROM settings WHERE key=?", (MARKS_KEY,)).fetchone()
        value = json.loads(row[0]) if row else {}
        return value.get("marks", {}) if value.get("day") == day_key(self.clock.now()) else {}

    def _save(self, connection, marks):
        connection.execute("INSERT INTO settings(key,value_json) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                           (MARKS_KEY, encode({"day": day_key(self.clock.now()), "marks": marks})))

    def mark(self, item_id: str, state: str, note: str = "", previous_stage: str | None = None, text: str = "") -> dict:
        if state not in STATES:
            raise ValueError("Unknown mark")
        marks = self.current()
        marks[item_id] = {"state": state, "note": note.strip()[:500], "previous_stage": previous_stage,
                          "text": text.strip()[:200], "at": self.clock.now().isoformat()}
        with self.store.transaction() as connection:
            self._save(connection, marks)
        return marks[item_id]

    def clear(self, item_id: str) -> dict | None:
        """Undo: forget today's mark and return what it was."""
        marks = self.current()
        previous = marks.pop(item_id, None)
        with self.store.transaction() as connection:
            self._save(connection, marks)
        return previous

    def announce_new_day(self) -> str | None:
        """The first time this is called on a new day it returns that day (the secretary should replan); else None."""
        today = day_key(self.clock.now())
        with self.store.transaction() as connection:
            row = connection.execute("SELECT value_json FROM settings WHERE key=?", (ANNOUNCED_KEY,)).fetchone()
            if row and json.loads(row[0]) == today:
                return None
            connection.execute("INSERT INTO settings(key,value_json) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                               (ANNOUNCED_KEY, encode(today)))
        return today

    def evening_followup(self) -> list[str]:
        """Once per day from 18:00: the titles the user marked "did part of it" today, so the secretary can ask about them."""
        now = self.clock.now().astimezone()
        if now.hour < EVENING_HOUR and now.hour >= DAY_STARTS_AT_HOUR:
            return []
        partly = [mark.get("text") or item_id for item_id, mark in self.current().items() if mark["state"] == "progress"]
        if not partly:
            return []
        today = day_key(self.clock.now())
        with self.store.transaction() as connection:
            row = connection.execute("SELECT value_json FROM settings WHERE key=?", (EVENING_KEY,)).fetchone()
            if row and json.loads(row[0]) == today:
                return []
            connection.execute("INSERT INTO settings(key,value_json) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                               (EVENING_KEY, encode(today)))
        return partly
