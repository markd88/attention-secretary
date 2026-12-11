"""Durable terminal delivery phases: an unknown submission is never blindly replayed."""
from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

from attention.runtime.store import encode

ROUTINE_CHECK = "Scheduled 30-minute check"  # PERIODIC_PURPOSE in goals/secretary.py starts with this
PREFIX = "terminal_delivery:"
RECEIPT_BYTES = 2 * 1024 * 1024


class TerminalDeliveries:
    def __init__(self, store):
        self.store = store

    def prepare(self, terminal, event_ids,inspection_cursor=None):
        ident = str(uuid4())
        value = {"id": ident, "run_id": terminal.run_id, "event_ids": list(event_ids),
                 "phase": "prepared", "hook_file": str(terminal.hook_file)}
        if inspection_cursor is not None:
            if type(inspection_cursor) is not int or inspection_cursor<0:raise ValueError("Invalid inspection cursor")
            value['inspection_cursor']=inspection_cursor
        with self.store.transaction() as connection:
            self.store.claim(value["event_ids"], value["run_id"])
            connection.execute("INSERT INTO settings(key,value_json) VALUES (?,?)", (PREFIX + ident, encode(value)))
        return ident

    def phase(self, ident, phase, note_id=None):
        if ident is None:
            return
        with self.store.transaction() as connection:
            row = connection.execute("SELECT value_json FROM settings WHERE key=?", (PREFIX + ident,)).fetchone()
            if not row:
                return
            value = json.loads(row[0])
            value["phase"] = phase
            if note_id:
                value["note_id"] = note_id
            connection.execute("UPDATE settings SET value_json=? WHERE key=?", (encode(value), PREFIX + ident))

    def complete(self, ident):
        if ident is None:
            return False
        with self.store.transaction() as connection:
            row = connection.execute("SELECT value_json FROM settings WHERE key=?", (PREFIX + ident,)).fetchone()
            if not row:
                return False
            value = json.loads(row[0])
            # A Stop only confirms the Host batch if its prompt had a matching receipt first.
            if value["phase"] != "submitted":
                return False
            self.store.finish_events(value["event_ids"], value["run_id"])
            if 'inspection_cursor' in value:
                old=connection.execute("SELECT value_json FROM settings WHERE key='inspection_completed_cursor'").fetchone()
                cursor=max(json.loads(old[0]) if old else 0,value['inspection_cursor'])
                connection.execute("INSERT INTO settings VALUES ('inspection_completed_cursor',?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",(encode(cursor),))
            connection.execute("DELETE FROM settings WHERE key=?", (PREFIX + ident,))
        return True

    def unfinished(self, ident):
        """The turn these were typed into failed. Never typed yet: back to the queue. Otherwise the secretary may have
        done part of it: routine checks are dropped and the rest come back as a notice to check and finish."""
        with self.store.transaction() as connection:
            row = connection.execute("SELECT value_json FROM settings WHERE key=?", (PREFIX + ident,)).fetchone()
        if not row:
            return
        value = json.loads(row[0])
        if value["phase"] == "prepared":
            with self.store.transaction() as connection:
                for event_id in value["event_ids"]:
                    connection.execute("UPDATE inbox_events SET state='pending',claimed_by=NULL WHERE event_id=? AND state='claimed' AND claimed_by=?", (event_id, value["run_id"]))
                connection.execute("DELETE FROM settings WHERE key=?", (PREFIX + ident,))
            return
        self._uncertain(value, check_again=True)

    def _receipt_complete(self, value):
        """Read only this run's private local log; bounded and never a model-selected path."""
        if not value.get("note_id"):
            return False
        try:
            path = Path(value["hook_file"])
            if path.is_symlink():
                return False
            seen = False
            session = None
            for line in _tail_lines(path, RECEIPT_BYTES):
                try:
                    payload = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(payload, dict):
                    continue
                if payload.get("attention_delivery_id") == value["note_id"]:
                    session = payload.get("session_id")
                    seen = True
                elif seen and payload.get("hook_event_name") == "Stop" and payload.get("session_id") == session:
                    return True
        except (OSError, ValueError):
            pass
        return False

    @staticmethod
    def _routine(connection, event_ids):
        """Scheduled 30-minute checks among these events: harmless to miss, so never worth asking the user about."""
        routine = []
        for event_id in event_ids:
            row = connection.execute("SELECT kind,payload_json FROM inbox_events WHERE event_id=?", (event_id,)).fetchone()
            if row and row[0] == "timer.due" and str(json.loads(row[1] or "{}").get("purpose", "")).startswith(ROUTINE_CHECK):
                routine.append(event_id)
        return routine

    def _drop_routine(self, connection, event_ids):
        """Mark routine checks done (the next one comes within 30 minutes); return the events that still matter."""
        routine = self._routine(connection, event_ids)
        for event_id in routine:
            connection.execute("UPDATE inbox_events SET state='processed',processed_at=?,claimed_by=NULL WHERE event_id=? AND state!='processed'",
                               (self.store.clock.now().isoformat(), event_id))
        return [event_id for event_id in event_ids if event_id not in routine]

    def _uncertain(self, value, check_again=False):
        """It's unknown whether the secretary saw these. Never replay them blindly and never ask the user: routine
        checks are dropped, and for the rest the secretary gets a notice to check its records and finish what's undone.
        check_again (the turn failed): a dropped check is followed by one fresh check, which waits out the terminal's
        retry pause like anything else, so a service that recovered is seen to work within minutes."""
        with self.store.transaction() as connection:
            routine = self._routine(connection, value["event_ids"])
            remaining = self._drop_routine(connection, value["event_ids"])
            if remaining:
                self._notify_secretary(connection, value["id"], remaining)
            elif routine and check_again:
                self._check_again(connection, routine[-1])
            connection.execute("DELETE FROM settings WHERE key=?", (PREFIX + value["id"],))

    def _check_again(self, connection, event_id):
        from uuid import uuid4 as _uuid
        from attention.contracts import ActorContext, RuntimeEvent
        row = connection.execute("SELECT payload_json,goal_id FROM inbox_events WHERE event_id=?", (event_id,)).fetchone()
        ident = str(_uuid())
        self.store.ingest(RuntimeEvent(event_id=ident, source="timer", source_key="check-again:" + ident, kind="timer.due",
                                       goal_id=row[1], payload=json.loads(row[0] or "{}"), created_at=self.store.clock.now()),
                          ActorContext(kind="host", actor_id="terminal-deliveries"))

    def _notify_secretary(self, connection, delivery_id, event_ids):
        from datetime import datetime
        from uuid import uuid4 as _uuid
        from attention.contracts import ActorContext, RuntimeEvent
        events = []
        for event_id in event_ids:
            row = connection.execute("SELECT kind,payload_json FROM inbox_events WHERE event_id=?", (event_id,)).fetchone()
            if row is None:
                continue
            payload = json.loads(row[1] or "{}")
            if row[0] == "delivery.unconfirmed":   # a notice that failed too: carry what it was about, not the notice
                events.extend(entry for entry in payload.get("events", []) if isinstance(entry, dict))
                connection.execute("UPDATE inbox_events SET state='processed',processed_at=?,claimed_by=NULL WHERE event_id=? AND state!='processed'",
                                   (self.store.clock.now().isoformat(), event_id))
                continue
            report = payload.get("report") if isinstance(payload.get("report"), dict) else {}
            text = payload.get("text") or payload.get("purpose") or report.get("summary") or payload.get("summary") or ""
            events.append({"event_id": event_id, "kind": row[0], "execution_id": payload.get("execution_id"), "text": str(text)[:300]})
            connection.execute("UPDATE inbox_events SET state='processed',processed_at=?,claimed_by=NULL WHERE event_id=? AND state!='processed'",
                               (self.store.clock.now().isoformat(), event_id))
        if events:
            self.store.ingest(RuntimeEvent(event_id=str(_uuid()), source="host", source_key="unconfirmed:" + delivery_id,
                                           kind="delivery.unconfirmed", goal_id="__office__", payload={"events": events},
                                           created_at=self.store.clock.now()),
                              ActorContext(kind="host", actor_id="terminal-deliveries"))

    def recover(self, active_run_ids):
        with self.store.transaction() as connection:
            rows = connection.execute("SELECT value_json FROM settings WHERE key LIKE ?", (PREFIX + "%",)).fetchall()
        for row in rows:
            value = json.loads(row[0])
            if value["run_id"] in active_run_ids:
                continue
            if value["phase"] == "uncertain":   # already handed to the secretary; never replayed blindly
                continue
            with self.store.transaction() as connection:
                if value["phase"] == "prepared":
                    for event_id in value["event_ids"]:
                        connection.execute("UPDATE inbox_events SET state='pending',claimed_by=NULL WHERE event_id=? AND state='claimed' AND claimed_by=?", (event_id, value["run_id"]))
                    connection.execute("DELETE FROM settings WHERE key=?", (PREFIX + value["id"],))
                elif self._receipt_complete(value):
                    # Reconciliation may have unclaimed the run already; reclaim only this batch.
                    self.store.claim(value["event_ids"], value["run_id"])
                    self.phase(value["id"], "submitted")
                    self.complete(value["id"])
                else:
                    self._uncertain(value)


def _tail_lines(path: Path, limit: int):
    size = path.stat().st_size
    with path.open("rb") as stream:
        if size > limit:
            stream.seek(size - limit)
        data = stream.read(limit)
    if size > limit:
        split = data.find(b"\n")
        if split < 0:
            return []
        data = data[split + 1:]
    return data.decode("utf-8", "replace").splitlines()
