"""Canonical local records and versioned evidence."""
from __future__ import annotations

from datetime import timedelta
import hashlib
import json
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from attention.contracts import ActorContext
from attention.runtime.store import encode


class ItemFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=500)
    kind: str = Field(default="idea", pattern=r"^(idea|task|project|information)$")
    stage: str = Field(
        default="exploring",
        pattern=r"^(exploring|planned|in_progress|waiting|result_ready|completed)$",
    )
    summary: str = Field(default="", max_length=40000)
    next_action: str = Field(default="", max_length=8000)
    project_id: str | None = None
    capture_only: bool = False
    deadline: dict | None = None
    # The folder this work happens in (a code repository, a document folder). Executors for this item start there.
    project_dir: str | None = Field(default=None, max_length=1000)


def validate_project_dir(value):
    if value is None:
        return None
    path = Path(str(value)).expanduser()
    if not path.is_absolute():
        raise ValueError("A project folder must be an absolute path")
    path = path.resolve()
    if not path.is_dir():
        raise ValueError(f"The project folder does not exist: {path}")
    if path == Path.home() or path == Path("/"):
        raise ValueError("Pick the project's own folder, not the home or root folder")
    return str(path)


def deleted_body(ident: str) -> dict:
    """What is left of a deleted item: its id and nothing the user wrote. Closed, so nothing picks it up again."""
    defaults = {name: field.default for name, field in ItemFields.model_fields.items() if not field.is_required()}
    return {**defaults, "id": ident, "title": "", "stage": "cancelled", "deleted": True}


DEADLINE_KEYS = {"kind", "on", "event_id", "offset", "unit", "strength", "rule"}


def validate_deadline(value):
    """fixed: an ISO date; relative: an event plus an offset. Inferred deadlines must say why."""
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - DEADLINE_KEYS:
        raise ValueError("Deadline accepts kind, on, event_id, offset, unit, strength and rule")
    if value.get("strength") not in {"hard", "soft", "inferred"}:
        raise ValueError("Deadline strength must be hard, soft or inferred")
    if value.get("kind") == "fixed":
        import datetime as _dt
        try:
            _dt.date.fromisoformat(str(value.get("on")))
        except ValueError as error:
            raise ValueError("A fixed deadline needs an ISO date like 2026-12-04") from error
    elif value.get("kind") == "relative":
        if not isinstance(value.get("event_id"), str) or value.get("unit") not in {"calendar_days", "business_days"}:
            raise ValueError("A relative deadline needs an event_id and a unit")
        if value.get("offset") is not None and type(value.get("offset")) is not int:
            raise ValueError("A relative deadline offset must be an integer")
    else:
        raise ValueError("Deadline kind must be fixed or relative")
    if value["strength"] == "inferred" and not (isinstance(value.get("rule"), str) and 1 <= len(value["rule"].strip()) <= 500):
        raise ValueError("An inferred deadline must state its reason in rule")
    return value


class Ledger:
    def __init__(self, store):
        self.store = store

    def _actor(self, actor: ActorContext) -> None:
        if actor.kind not in {"user", "main", "host"}:
            raise PermissionError("Execution reporters cannot mutate the secretary ledger")
        if actor.kind == "main":
            with self.store.transaction() as connection:
                row = connection.execute(
                    "SELECT state,role,goal_id FROM runs WHERE run_id=?", (actor.run_id,)
                ).fetchone()
            if not row or row["state"] != "running" or row["role"] != "main" or row["goal_id"] != "__office__":
                raise PermissionError("Ledger tools require the active secretary")

    def _sources(self, refs: list[str]) -> None:
        if not isinstance(refs, list) or not refs or len(refs) > 100:
            raise ValueError("At least one persisted source reference is required")
        with self.store.transaction() as connection:
            for ref in refs:
                if not isinstance(ref, str) or not ref or len(ref) > 2000:
                    raise ValueError("Invalid source reference")
                found = any(
                    connection.execute(f"SELECT 1 FROM {table} WHERE {column}=?", (ref,)).fetchone()
                    for table, column in (
                        ("inbox_events", "event_id"), ("sources", "source_id"),
                        ("artifacts", "artifact_id"), ("business_records", "id"),
                        ("execution_reports", "report_id"),
                    )
                )
                if not found:
                    raise ValueError("Source reference has not been captured")

    USER_WORD_WINDOW = timedelta(minutes=30)

    def _require_user_word(self, refs: list[str], action: str = "mark work done") -> None:
        """Only the user decides work is done. The secretary may record it on their word: one of the sources must be
        a message the user sent themself (typed in a terminal or sent from the app) within the last 30 minutes."""
        since = (self.store.clock.now() - self.USER_WORD_WINDOW).isoformat()
        with self.store.transaction() as connection:
            for ref in refs:
                if connection.execute(
                    "SELECT 1 FROM inbox_events WHERE event_id=? AND source='user' AND actor_kind='user' "
                    "AND kind IN ('user.typed','user.message') AND created_at>=?", (ref, since)).fetchone():
                    return
            recent = connection.execute(
                "SELECT event_id,payload_json FROM inbox_events WHERE source='user' AND actor_kind='user' "
                "AND kind IN ('user.typed','user.message') AND created_at>=? ORDER BY rowid DESC LIMIT 5", (since,)).fetchall()
        listed = "; ".join(f"{row['event_id']}: {json.loads(row['payload_json']).get('text', '')[:80]!r}" for row in recent)
        raise PermissionError(
            f"Only the user can {action}. If the user has just told you to, cite that exact message of theirs as a "
            "source_ref; otherwise ask them. Their messages from the last 30 minutes: " + (listed or "none"))

    def _write(self, connection, ident, collection, body, actor, refs, expected=None, kind="updated"):
        existing = connection.execute("SELECT * FROM business_records WHERE id=?", (ident,)).fetchone()
        if expected is not None and (not existing or existing["revision"] != expected):
            raise ValueError("Record revision changed; reload before updating")
        if existing and existing["collection"] != collection:
            raise ValueError("Record ID belongs to another collection")
        revision = existing["revision"] + 1 if existing else 1
        stamp = self.store.clock.now().isoformat()
        content = encode(body)
        if len(content.encode()) > 256 * 1024:
            raise ValueError("Record exceeds the supported size")
        connection.execute(
            "INSERT INTO business_records(id,collection,body_json,revision,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
            "body_json=excluded.body_json,revision=excluded.revision,updated_at=excluded.updated_at",
            (ident, collection, content, revision, stamp, stamp),
        )
        connection.execute(
            "INSERT INTO business_events VALUES (?,?,?,?,?,?,?,?)",
            (str(uuid4()), ident, kind, content, actor.model_dump_json(), encode(refs), revision, stamp),
        )
        connection.execute("DELETE FROM business_search WHERE id=?", (ident,))
        connection.execute(
            "INSERT INTO business_search(id,title,content) VALUES (?,?,?)",
            (ident, body.get("title", ident), content),
        )
        return revision

    def record(self, ident: str) -> dict:
        with self.store.transaction() as connection:
            row = connection.execute("SELECT * FROM business_records WHERE id=?", (ident,)).fetchone()
        if row is None:
            raise ValueError("Unknown record")
        return {
            "id": row["id"], "collection": row["collection"], "revision": row["revision"],
            "archived": bool(row["archived"]), "created_at": row["created_at"],
            "updated_at": row["updated_at"], "data": json.loads(row["body_json"]),
        }

    def item(self, ident: str) -> dict:
        record = self.record(ident)
        body = record.pop("data")
        if record["collection"] != "items":
            raise ValueError("Record is not a work item")
        return {**body, **record}

    def structure(self) -> dict:
        """Workstreams and dated events, so the window can group items and explain relative deadlines."""
        with self.store.transaction() as connection:
            rows = connection.execute(
                "SELECT collection,body_json FROM business_records WHERE collection IN ('workstreams','events') "
                "AND archived=0 ORDER BY rowid"
            ).fetchall()
        workstreams, events = [], []
        for row in rows:
            body = json.loads(row["body_json"])
            if row["collection"] == "workstreams":
                workstreams.append({"id": body["id"], "title": body["title"], "status": body.get("status")})
            else:
                events.append({"id": body["id"], "title": body["title"],
                               "occurred_on": body.get("occurred_on"), "planned": body.get("planned")})
        return {"workstreams": workstreams, "events": events}

    def require_line(self, ident: str) -> None:
        """An item's project_id names the line (area of work) it belongs to; it must be an existing line."""
        with self.store.transaction() as connection:
            row = connection.execute("SELECT 1 FROM business_records WHERE id=? AND collection='workstreams' AND archived=0",
                                     (ident,)).fetchone()
        if row is None:
            raise ValueError("Unknown line: use an ID from get_overview's lines, or create the line first")

    def create_line(self, title: str, actor: ActorContext, source_refs: list[str]) -> dict:
        """A line (area of work: 工作, 创业, NIW…) that items are grouped under. Only on the user's word."""
        title = " ".join((title or "").split())
        if not title or len(title) > 60:
            raise ValueError("A line needs a short title (at most 60 characters)")
        with self.store.transaction() as connection:
            for row in connection.execute("SELECT id,body_json FROM business_records WHERE collection='workstreams' AND archived=0"):
                if json.loads(row["body_json"])["title"].casefold() == title.casefold():
                    return {"id": row["id"], "title": title, "existing": True}
        self._require_user_word(source_refs, "add a line")
        ident = "line-" + hashlib.sha256(title.casefold().encode()).hexdigest()[:16]
        with self.store.transaction() as connection:
            self._write(connection, ident, "workstreams", {"id": ident, "title": title, "status": "active"}, actor,
                        source_refs, kind="created")
        return {"id": ident, "title": title, "existing": False}

    def stage_counts(self) -> dict[str, int]:
        """How many open (non-archived) work items sit in each stage; cheap enough for the status poll."""
        counts: dict[str, int] = {}
        with self.store.transaction() as connection:
            rows = connection.execute("SELECT body_json FROM business_records WHERE collection='items' AND archived=0").fetchall()
        for row in rows:
            stage = json.loads(row["body_json"]).get("stage")
            if stage:
                counts[stage] = counts.get(stage, 0) + 1
        return counts

    def list_items(self, query: str = "", limit: int = 100, offset: int = 0, snapshot: str | None = None,
                   open_only: bool = False) -> dict:
        if not 1 <= limit <= 200 or offset < 0 or len(query) > 500:
            raise ValueError("Invalid item query")
        if snapshot is not None and (len(snapshot) != 64 or any(c not in "0123456789abcdef" for c in snapshot)):
            raise ValueError("Invalid item snapshot")
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        condition = "collection='items' AND archived=0"
        if open_only:   # the window's list: done work moves to the 已完成 page
            condition += " AND json_extract(body_json,'$.stage')!='completed'"
        args = []
        if query:
            condition += " AND body_json LIKE ? ESCAPE '\\'"
            args.append("%" + escaped + "%")
        with self.store.transaction() as connection:
            # A global revision digest also invalidates search pages after edits/archives.
            basis = [tuple(row) for row in connection.execute(
                "SELECT id,revision,archived FROM business_records WHERE collection='items' ORDER BY id"
            )]
            current = hashlib.sha256(encode(basis).encode()).hexdigest()
            if snapshot is not None and snapshot != current:
                raise ValueError("Item snapshot changed; reload before paging")
            total = connection.execute(
                "SELECT COUNT(*) FROM business_records WHERE " + condition, args
            ).fetchone()[0]
            rows = connection.execute(
                "SELECT id FROM business_records WHERE " + condition
                + " ORDER BY updated_at DESC,id LIMIT ? OFFSET ?", (*args, limit, offset),
            ).fetchall()
            return {"items": [self.item(row["id"]) for row in rows], "total": total,
                    "offset": offset, "snapshot": current}

    def list_done(self, limit: int = 200, offset: int = 0) -> dict:
        """Done items, most recently done first; items done before this was recorded count from their last change."""
        if not 1 <= limit <= 200 or offset < 0:
            raise ValueError("Invalid item page")
        condition = "collection='items' AND archived=0 AND json_extract(body_json,'$.stage')='completed'"
        with self.store.transaction() as connection:
            total = connection.execute("SELECT COUNT(*) FROM business_records WHERE " + condition).fetchone()[0]
            rows = connection.execute(
                "SELECT id,updated_at FROM business_records WHERE " + condition
                + " ORDER BY COALESCE(json_extract(body_json,'$.completed_at'),updated_at) DESC,id LIMIT ? OFFSET ?",
                (limit, offset)).fetchall()
        items = []
        for row in rows:
            item = self.item(row["id"])
            item.setdefault("completed_at", row["updated_at"])
            items.append(item)
        return {"items": items, "total": total, "offset": offset}

    def create_item(self, fields: dict, actor: ActorContext, source_refs: list[str], user_approved: bool = False) -> dict:
        """user_approved: the user approved this exact draft (the secretary cites their message), so a deadline they
        stated may be recorded as hard or soft, not only as the secretary's inference."""
        self._actor(actor)
        self._sources(source_refs)
        body = ItemFields.model_validate(fields).model_dump()
        if not body["title"].strip():
            raise ValueError("Item title must not be blank")
        if body["stage"] == "completed" and actor.kind != "user":
            self._require_user_word(source_refs)
        body["deadline"] = validate_deadline(body["deadline"])
        body["project_dir"] = validate_project_dir(body.get("project_dir"))
        if body["project_dir"] and actor.kind != "user":
            self._require_user_word(source_refs, "set a task's project folder")
        if body["deadline"] and actor.kind != "user" and body["deadline"]["strength"] != "inferred" and not user_approved:
            raise PermissionError("The secretary may only add inferred deadlines")
        if body["project_id"]:
            self.require_line(body["project_id"])
        identity = {"sources": sorted(set(source_refs)), "title": body["title"].strip().casefold(),
                    "kind": body["kind"], "project_id": body["project_id"]}
        ident = "item-" + hashlib.sha256(encode(identity).encode()).hexdigest()[:32]
        if body["stage"] == "completed":
            body.update(completed_at=self.store.clock.now().isoformat(), stage_before_done="planned")
        with self.store.transaction() as connection:
            existing = connection.execute("SELECT archived FROM business_records WHERE id=?", (ident,)).fetchone()
            if existing and existing["archived"]:
                # The same request made an item that was since deleted: asking again makes a new one.
                ident = "item-" + uuid4().hex
            elif existing:
                return self.item(ident)
            body["id"] = ident
            self._write(connection, ident, "items", body, actor, source_refs, kind="created")
        return self.item(ident)

    def attach_project_dir(self, ident, path, actor):
        """Record the folder of a Claude session the user confirmed linking to this item as its project folder."""
        value = validate_project_dir(path)
        with self.store.transaction() as connection:
            record = self.record(ident)
            body = record["data"]
            body["project_dir"] = value
            self._write(connection, ident, record["collection"], body, actor, [ident], record["revision"], kind="project_dir")
        return self.item(ident)

    def update_item(self, ident, fields, expected_revision, actor, source_refs):
        self._actor(actor)
        self._sources(source_refs)
        if type(expected_revision) is not int:
            raise ValueError("Expected revision must be an integer")
        if not fields or set(fields) - set(ItemFields.model_fields):
            raise ValueError("Only secretary item fields may be updated")
        if fields.get("stage") == "completed" and actor.kind != "user":
            self._require_user_word(source_refs)
        if "project_dir" in fields:
            # Executors start in this folder with the user's own permissions: only the user's word sets it.
            fields = {**fields, "project_dir": validate_project_dir(fields["project_dir"])}
            if actor.kind != "user" and fields["project_dir"] != self.item(ident).get("project_dir"):
                self._require_user_word(source_refs, "set a task's project folder")
        if "deadline" in fields:
            fields = {**fields, "deadline": validate_deadline(fields["deadline"])}
            if actor.kind != "user":
                existing = (self.item(ident).get("deadline") or {})
                if fields["deadline"] is None or fields["deadline"]["strength"] != "inferred":
                    raise PermissionError("The secretary may only add inferred deadlines")
                if existing and existing.get("strength") != "inferred":
                    raise PermissionError("A deadline the user confirmed cannot be changed by the secretary")
        with self.store.transaction() as connection:
            current = self.item(ident)
            if current["archived"]:
                raise ValueError("This item was deleted")
            parsed = ItemFields.model_validate({
                key: fields.get(key, current.get(key, spec.default))
                for key, spec in ItemFields.model_fields.items()
            }).model_dump()
            if not parsed["title"].strip():
                raise ValueError("Item title must not be blank")
            if parsed["project_id"]:
                self.require_line(parsed["project_id"])
            body = self.record(ident)["data"]
            body.update(parsed)
            self._note_done(body, current["stage"])
            if "project_dir" in fields:
                body["workspace_choice"]="existing" if fields["project_dir"] else "undecided"
            self._write(connection, ident, "items", body, actor, source_refs, expected_revision)
        return self.item(ident)

    def _note_done(self, body, previous_stage):
        """Done items carry when they were done (the 已完成 page groups by it) and the stage to restore them to."""
        if body["stage"] != "completed":
            body.pop("completed_at", None)
            body.pop("stage_before_done", None)
        elif previous_stage != "completed":
            body["completed_at"] = self.store.clock.now().isoformat()
            body["stage_before_done"] = previous_stage

    def restore_item(self, ident, expected_revision, actor, source_refs):
        """Put a done item back on the list in the stage it had before it was done."""
        item = self.item(ident)
        if item["stage"] != "completed":
            raise ValueError("Only a done item can be restored")
        return self.update_item(ident, {"stage": item.get("stage_before_done") or "planned"}, expected_revision,
                                actor, source_refs)

    def delete_item(self, ident, expected_revision, actor):
        """Erase an item for good: its content and every earlier version. Only the user deletes.

        An empty record stays under the id, because the task's own executions still point at it; nothing shows it."""
        if actor.kind != "user":
            raise PermissionError("Only the user can delete an item")
        if type(expected_revision) is not int:
            raise ValueError("Expected revision must be an integer")
        with self.store.transaction() as connection:
            current = self.item(ident)
            if current.get("deleted"):
                return {"deleted": ident}
            connection.execute("DELETE FROM business_events WHERE record_id=?", (ident,))
            self._write(connection, ident, "items", deleted_body(ident), actor, [], expected_revision, kind="deleted")
            connection.execute("UPDATE business_records SET archived=1 WHERE id=?", (ident,))
            connection.execute("DELETE FROM business_search WHERE id=?", (ident,))
        return {"deleted": ident}

    def history(self, ident, limit=100, offset=0):
        self.record(ident)
        if not 1 <= limit <= 200 or offset < 0:
            raise ValueError("Invalid history page")
        with self.store.transaction() as connection:
            rows = connection.execute(
                "SELECT * FROM business_events WHERE record_id=? ORDER BY revision DESC "
                "LIMIT ? OFFSET ?", (ident, limit, offset),
            ).fetchall()
        return [
            {"event_id": row["event_id"], "kind": row["kind"], "revision": row["revision"],
             "data": json.loads(row["body_json"]), "actor": json.loads(row["actor_json"]),
             "source_refs": json.loads(row["source_refs_json"]), "created_at": row["created_at"]}
            for row in rows
        ]

    def save_knowledge(self, title, content, domain, source_refs, actor, ident=None, expected_revision=None):
        self._actor(actor)
        self._sources(source_refs)
        if domain not in {"personal", "project", "decision", "research"}:
            raise ValueError("Unknown knowledge domain")
        if not isinstance(title, str) or not title.strip() or len(title) > 500:
            raise ValueError("Knowledge needs a short title")
        if not isinstance(content, str) or not content.strip() or len(content) > 100000:
            raise ValueError("Knowledge content must be nonempty and bounded")
        if ident is not None:
            current = self.record(ident)
            if current["collection"] != "knowledge" or expected_revision is None:
                raise ValueError("Knowledge corrections require the current version")
        creating = ident is None
        ident = ident or "knowledge-" + hashlib.sha256(encode({
            "sources": sorted(set(source_refs)), "title": title.strip().casefold(), "domain": domain,
        }).encode()).hexdigest()[:32]
        body = {"id": ident, "title": title, "content": content, "domain": domain, "source_refs": source_refs}
        with self.store.transaction() as connection:
            if creating and connection.execute("SELECT 1 FROM business_records WHERE id=?", (ident,)).fetchone():
                return self.record(ident)
            self._write(connection, ident, "knowledge", body, actor, source_refs, expected_revision)
        return self.record(ident)

    def search_knowledge(self, query="", limit=20):
        if not isinstance(query, str) or len(query) > 500 or not 1 <= limit <= 100:
            raise ValueError("Invalid knowledge query")
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        with self.store.transaction() as connection:
            rows = connection.execute(
                "SELECT id FROM business_records WHERE collection='knowledge' AND archived=0 "
                "AND body_json LIKE ? ESCAPE '\\' ORDER BY updated_at DESC LIMIT ?",
                ("%" + escaped + "%", limit),
            ).fetchall()
        return [self.record(row["id"]) for row in rows]

    def export_markdown(self) -> str:
        records = self.list_items(limit=200)
        lines = ["# Secretary Work Ledger", "", "Read-only export; the local database is authoritative.", ""]
        for offset in range(0, max(records["total"], 1), 200):
            for item in self.list_items(limit=200, offset=offset)["items"]:
                lines.extend([
                    "## " + item["title"].replace("\n", " "), "",
                    "- ID: " + item["id"], "- Stage: " + item["stage"],
                    "- Updated: " + item["updated_at"], "",
                    item["summary"], "", "Next: " + item["next_action"], "",
                ])
        return "\n".join(lines)


class TaskRecords:
    """The ledger plus the Attention data folder, which agents must never touch."""

    def __init__(self, store, paths):
        self.store, self.ledger = store, Ledger(store)
        self.runtime_root = Path(paths.root_dir)
