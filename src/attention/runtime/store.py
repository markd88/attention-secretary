"""Transactional runtime persistence. Authority originates at host ingress, not event text."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import threading

from attention.contracts import ActorContext, ClockProtocol, JsonObject, RuntimeEvent

SCHEMA_VERSION = 2


def encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


class RuntimeStore:
    def __init__(self, database: Path, clock: ClockProtocol):
        self.database = Path(database)
        self.clock = clock
        self._connection: sqlite3.Connection | None = None
        self._lock = threading.RLock()
        self._depth = 0

    def migrate(self) -> None:
        with self._lock:
            if self._connection is not None:
                version = self._connection.execute("PRAGMA user_version").fetchone()[0]
                if version != SCHEMA_VERSION:
                    raise ValueError("Unsupported runtime database version")
                return
            if self.database.is_symlink():
                raise ValueError("Refuse symlinked runtime database")
            if self.database.exists():
                with self.database.open("rb") as file:
                    if file.read(16) != b"SQLite format 3\x00":
                        raise ValueError("Invalid runtime database; not reset")
            self.database.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            connection = sqlite3.connect(self.database, isolation_level=None, check_same_thread=False)
            connection.row_factory = sqlite3.Row
            try:
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version not in (0, SCHEMA_VERSION):
                    raise ValueError("Unsupported runtime database version")
                tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if version == 0 and tables:
                    raise ValueError("Refuse unrecognized SQLite database")
                if version and not {"inbox_events", "runs", "checkpoints", "settings"} <= tables:
                    raise ValueError("Runtime database schema is incomplete")
                if version == 0:
                    steps = [Path(__file__).with_name(name).read_text(encoding="utf-8") for name in ("schema.sql", "secretary.sql")]
                    connection.executescript(
                        "BEGIN IMMEDIATE;\n" + "\n".join(steps)
                        + f"\nPRAGMA user_version={SCHEMA_VERSION};\nCOMMIT;"
                    )
                elif not {"business_records", "executions", "secretary_sessions", "secretary_projections"} <= tables:
                    raise ValueError("Secretary database schema is incomplete")
                connection.execute("PRAGMA journal_mode=WAL")
                connection.execute("PRAGMA foreign_keys=ON")
                os.chmod(self.database, 0o600)
                self._connection = connection
            except BaseException:
                if connection.in_transaction:
                    connection.rollback()
                connection.close()
                raise

    @contextmanager
    def transaction(self):
        with self._lock:
            if self._connection is None:
                raise ValueError("Runtime database has not been initialized")
            connection = self._connection
            depth = self._depth
            savepoint = f"nested_{depth}"
            connection.execute("BEGIN IMMEDIATE" if depth == 0 else f"SAVEPOINT {savepoint}")
            self._depth += 1
            try:
                yield connection
            except BaseException:
                if depth == 0:
                    connection.rollback()
                else:
                    connection.execute(f"ROLLBACK TO {savepoint}")
                    connection.execute(f"RELEASE {savepoint}")
                raise
            else:
                connection.commit() if depth == 0 else connection.execute(f"RELEASE {savepoint}")
            finally:
                self._depth -= 1

    def _validate_identity(self, event: RuntimeEvent, actor: ActorContext, connection) -> None:
        allowed = {"user": {"user"}, "main": {"agent"}, "worker": {"worker"}, "host": {"host", "timer"}}
        if event.source not in allowed[actor.kind] or (event.kind.startswith("user.") and actor.kind != "user"):
            raise ValueError("Event identity does not match authenticated ingress")
        if actor.kind in {"main", "worker"}:
            if not actor.run_id or event.run_id != actor.run_id:
                raise ValueError("Event identity references another run")
            run = connection.execute("SELECT goal_id,role,worker_id FROM runs WHERE run_id=?", (actor.run_id,)).fetchone()
            if run is None or run["role"] != actor.kind or run["goal_id"] != event.goal_id:
                raise ValueError("Event identity has no registered matching run")
            if actor.kind == "worker" and run["worker_id"] != actor.actor_id:
                raise ValueError("Event identity has another worker")

    def ingest(self, event: RuntimeEvent, actor: ActorContext) -> str:
        payload = encode(event.payload)
        content = encode({"source": event.source, "kind": event.kind, "goal_id": event.goal_id,
                          "run_id": event.run_id, "sequence": event.sequence, "payload": event.payload,
                          "actor_kind": actor.kind, "actor_id": actor.actor_id})
        digest = hashlib.sha256(content.encode()).hexdigest()
        with self.transaction() as connection:
            self._validate_identity(event, actor, connection)
            existing = connection.execute("SELECT event_id,content_hash FROM inbox_events WHERE source=? AND source_key=?",
                                          (event.source, event.source_key)).fetchone()
            if existing:
                if existing["content_hash"] != digest:
                    raise ValueError("Conflicting retry for an immutable event")
                return existing["event_id"]
            try:
                connection.execute(
                    "INSERT INTO inbox_events(event_id,source,source_key,kind,goal_id,run_id,sequence,payload_json,"
                    "created_at,actor_kind,actor_id,content_hash) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (event.event_id, event.source, event.source_key, event.kind, event.goal_id, event.run_id,
                     event.sequence, payload, event.created_at.isoformat(), actor.kind, actor.actor_id, digest),
                )
            except sqlite3.IntegrityError as error:
                raise ValueError("Conflicting event ID or run sequence") from error
        from attention.eventlog import of
        of(self).record("event_queued", kind=event.kind, source=event.source, event_id=event.event_id)
        return event.event_id

    def pending(self, goal_id: str | None = None) -> list[RuntimeEvent]:
        with self.transaction() as connection:
            sql = "SELECT * FROM inbox_events WHERE state='pending'"
            params = ()
            if goal_id is not None:
                sql += " AND goal_id=?"
                params = (goal_id,)
            rows = connection.execute(sql + " ORDER BY created_at,rowid", params).fetchall()
        return [RuntimeEvent(event_id=row["event_id"], source=row["source"], source_key=row["source_key"],
                             kind=row["kind"], goal_id=row["goal_id"], run_id=row["run_id"], sequence=row["sequence"],
                             payload=json.loads(row["payload_json"]), created_at=row["created_at"]) for row in rows]

    def claim(self, event_ids: list[str], run_id: str) -> None:
        if not run_id:
            raise ValueError("Claim requires a run ID")
        with self.transaction() as connection:
            for event_id in dict.fromkeys(event_ids):
                row = connection.execute("SELECT state,claimed_by FROM inbox_events WHERE event_id=?", (event_id,)).fetchone()
                if row is None or not (row["state"] == "pending" or (row["state"] == "claimed" and row["claimed_by"] == run_id)):
                    raise ValueError("Input missing or already owned by another run")
                connection.execute("UPDATE inbox_events SET state='claimed',claimed_by=? WHERE event_id=?", (run_id, event_id))

    def finish_events(self, event_ids: list[str], run_id: str) -> None:
        with self.transaction() as connection:
            for event_id in dict.fromkeys(event_ids):
                row = connection.execute("SELECT state,claimed_by FROM inbox_events WHERE event_id=?", (event_id,)).fetchone()
                if row is None or row["claimed_by"] != run_id or row["state"] not in {"claimed", "processed"}:
                    raise ValueError("Only the owning run may finish its input")
                connection.execute("UPDATE inbox_events SET state='processed',processed_at=? WHERE event_id=?",
                                   (self.clock.now().isoformat(), event_id))

    def put_checkpoint(self, goal_id: str, checkpoint: JsonObject) -> None:
        body = encode(checkpoint)
        with self.transaction() as connection:
            connection.execute("INSERT INTO checkpoints(goal_id,checkpoint_json,updated_at) VALUES (?,?,?) "
                               "ON CONFLICT(goal_id) DO UPDATE SET checkpoint_json=excluded.checkpoint_json,updated_at=excluded.updated_at",
                               (goal_id, body, self.clock.now().isoformat()))

    def get_checkpoint(self, goal_id: str) -> JsonObject | None:
        with self.transaction() as connection:
            row = connection.execute("SELECT checkpoint_json FROM checkpoints WHERE goal_id=?", (goal_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None
