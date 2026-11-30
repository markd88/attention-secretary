"""Durable local delivery retries never rerun the work that produced the result."""
import json
from uuid import uuid4

from attention.runtime.store import encode


class DeliveryService:
    def __init__(self, store):
        self.store = store

    def enqueue(self, goal_id: str, message: dict, dedupe_key: str) -> str:
        with self.store.transaction() as connection:
            existing = connection.execute("SELECT message_id FROM delivery_outbox WHERE dedupe_key=?", (dedupe_key,)).fetchone()
            if existing:
                return existing[0]
            ident = str(uuid4())
            connection.execute("INSERT INTO delivery_outbox(message_id,goal_id,message_json,dedupe_key,created_at) VALUES (?,?,?,?,?)",
                               (ident, goal_id, encode(message), dedupe_key, self.store.clock.now().isoformat()))
            return ident

    def pending(self):
        with self.store.transaction() as connection:
            rows = connection.execute("SELECT * FROM delivery_outbox WHERE state='pending' ORDER BY rowid").fetchall()
        return [{"message_id": row["message_id"], "goal_id": row["goal_id"], "message": json.loads(row["message_json"])} for row in rows]

    def ack(self, message_id: str, actor) -> None:
        if actor.kind not in {"user", "host"}:
            raise PermissionError("Worker cannot acknowledge delivery to the user")
        with self.store.transaction() as connection:
            connection.execute("UPDATE delivery_outbox SET state='delivered',delivered_at=? WHERE message_id=?",
                               (self.store.clock.now().isoformat(), message_id))
