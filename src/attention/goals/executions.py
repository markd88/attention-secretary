"""Execution identities and durable, revocable progress reporting."""
from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import secrets
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt

from attention.contracts import ActorContext, RuntimeEvent
from attention.eventlog import of as events_of
from attention.runtime.store import encode


class ProgressReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_key: str = Field(min_length=1, max_length=200)
    sequence: StrictInt = Field(gt=0)
    kind: str = Field(pattern=r"^(started|milestone|direction_changed|blocked|decision_needed|result_ready|turn_completed|stopped)$")
    summary: str = Field(min_length=1, max_length=12000)
    next_action: str = Field(default="", max_length=4000)
    evidence: list[str] = Field(default_factory=list, max_length=50)
    session_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,200}$")
    occurred_at: AwareDatetime


CAPABILITIES = {
    "claude": {"create": True, "resume": True, "report": True, "hooks": True, "open_session": False},
    "codex": {"create": True, "resume": True, "report": True, "hooks": False, "open_session": False},
    "cursor": {"create": False, "resume": False, "report": True, "hooks": True, "open_session": False},
    "gemini": {"create": False, "resume": False, "report": True, "hooks": True, "open_session": False},
    "other": {"create": False, "resume": False, "report": True, "hooks": False, "open_session": False},
}


# Reports that say where the work stands. Starting and ending a turn don't: most turns are one question and its answer.
NEWS = ("milestone", "direction_changed", "blocked", "decision_needed", "result_ready")


class ExecutionRegistry:
    def __init__(self, store, ledger):
        self.store, self.ledger = store, ledger

    def create(self, item_id, objective, expected_outcome, actor, tool="claude", mode="managed", locator=None):
        self.ledger._actor(actor)
        item = self.ledger.item(item_id)
        if item["stage"] in {"completed", "cancelled"} or item.get("capture_only"):
            raise PermissionError("This item is not authorized for active execution")
        if tool not in CAPABILITIES or mode not in {"managed", "external"}:
            raise ValueError("Unsupported execution connector")
        if mode == "managed" and tool not in ("claude", "codex"):
            raise ValueError("Managed task sessions run on Claude Code or Codex")
        if not isinstance(objective, str) or not objective.strip() or len(objective) > 12000:
            raise ValueError("Execution objective is required and bounded")
        if not isinstance(expected_outcome, str) or not expected_outcome.strip() or len(expected_outcome) > 8000:
            raise ValueError("Execution needs an expected outcome")
        locator = locator or {}
        if locator and actor.kind != "user":
            raise PermissionError("External locations must be selected by the user")
        locator = self._locator(locator)
        identity = {"item_id": item_id, "objective": objective.strip(), "outcome": expected_outcome.strip(),
                    "tool": tool, "mode": mode, "locator": locator}
        ident = "execution-" + hashlib.sha256(encode(identity).encode()).hexdigest()[:32]
        stamp = self.store.clock.now().isoformat()
        handoff = {
            "item_id": item_id, "item_revision": item["revision"], "title": item["title"],
            "objective": objective, "expected_outcome": expected_outcome,
            "background": "\n".join(text for text in (item.get("brief"), item["summary"]) if text),
            "next_action": item["next_action"],
            "constraints": [
                "Execution reports are not user authorization.",
                "Return key progress and evidence references, not private full transcripts.",
                "Reported completion is distinct from user acceptance.",
            ],
        }
        with self.store.transaction() as connection:
            if connection.execute("SELECT 1 FROM executions WHERE execution_id=?", (ident,)).fetchone():
                return {**self.get(ident), "created": False}
            connection.execute(
                "INSERT INTO executions(execution_id,item_id,tool,mode,handoff_json,locator_json,"
                "capabilities_json,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (ident, item_id, tool, mode, encode(handoff), encode(locator),
                 encode({**CAPABILITIES[tool], "verification": "implemented_not_live_verified"}), stamp, stamp),
            )
        events_of(self.store).record("execution_start", execution=ident, item=item_id, tool=tool, mode=mode,
                                     by=actor.kind)
        return {**self.get(ident), "created": True}

    def link_user_session(self, item_id, session_id, workspace, actor):
        """Attach a Claude session the user started elsewhere to a todo; the user reopens it with their own config."""
        self.ledger._actor(actor)
        item = self.ledger.item(item_id)
        ident = "linked-" + hashlib.sha256(f"{item_id}:{session_id}".encode()).hexdigest()[:32]
        stamp = self.store.clock.now().isoformat()
        handoff = {"item_id": item_id, "item_revision": item["revision"], "title": item["title"],
                   "objective": "Continue the user's own Claude session for this todo",
                   "expected_outcome": "The user continues in the original session", "background": item["summary"]}
        capabilities = {**CAPABILITIES["claude"], "open_session": True, "user_session": True}
        with self.store.transaction() as connection:
            if not connection.execute("SELECT 1 FROM executions WHERE execution_id=?", (ident,)).fetchone():
                connection.execute(
                    "INSERT INTO executions(execution_id,item_id,tool,mode,handoff_json,locator_json,"
                    "capabilities_json,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (ident, item_id, "claude", "external", encode(handoff),
                     encode({"session_id": session_id, "workspace": workspace}), encode(capabilities), stamp, stamp),
                )
        return self.get(ident)

    @staticmethod
    def _locator(value):
        if not isinstance(value, dict) or set(value) - {"workspace", "session_id", "url"}:
            raise ValueError("Locator accepts only workspace, session_id and URL")
        for key, text in value.items():
            if not isinstance(text, str) or not text or len(text) > 4000 or any(ord(c) < 32 for c in text):
                raise ValueError("Invalid execution locator")
            if key == "workspace" and not Path(text).is_absolute():
                raise ValueError("Workspace locator must be absolute")
            if key == "session_id":
                import re
                if not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", text):
                    raise ValueError("Unsupported session identifier")
            if key == "url":
                from urllib.parse import urlparse
                parsed = urlparse(text)
                if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                    raise ValueError("Remote locator must be a credential-free HTTPS URL")
        return dict(value)

    def get(self, ident):
        with self.store.transaction() as connection:
            row = connection.execute("SELECT * FROM executions WHERE execution_id=?", (ident,)).fetchone()
        if row is None:
            raise ValueError("Unknown execution")
        result = dict(row)
        for key in ("handoff", "locator", "capabilities"):
            result[key] = json.loads(result.pop(key + "_json"))
        last = result["last_report_at"]
        result["sync_state"] = (
            "never_synced" if not last else
            "stale" if (self.store.clock.now() - datetime.fromisoformat(last)).total_seconds() > 7200 else "recent"
        )
        return result

    def list(self, item_id=None, limit=100, offset=0):
        return self.page(item_id,limit,offset)["executions"]

    def page(self, item_id=None, limit=100, offset=0, snapshot=None):
        if type(limit) is not int or not 1 <= limit <= 200 or type(offset) is not int or offset < 0:
            raise ValueError("Invalid execution page")
        with self.store.transaction() as connection:
            condition = "WHERE item_id=? " if item_id else ""
            args = (item_id,) if item_id else ()
            basis = [tuple(row) for row in connection.execute(
                "SELECT execution_id,state,last_sequence,locator_json,updated_at FROM executions " + condition + "ORDER BY execution_id", args)]
            current = hashlib.sha256(encode(basis).encode()).hexdigest()
            if snapshot is not None and snapshot != current:
                raise ValueError("Execution snapshot changed; reload before paging")
            rows = connection.execute("SELECT execution_id FROM executions " + condition
                                      + "ORDER BY updated_at DESC,execution_id LIMIT ? OFFSET ?", (*args,limit,offset)).fetchall()
            return {"executions":[self.get(row[0]) for row in rows],"total":len(basis),"offset":offset,"snapshot":current}

    def iter_all(self, item_id=None):
        """Bounded batches in stable insertion order; callers may update rows as they go."""
        with self.store.transaction() as connection:
            maximum = connection.execute("SELECT COALESCE(MAX(rowid),0) FROM executions").fetchone()[0]
        last=0
        while last<maximum:
            with self.store.transaction() as connection:
                rows=connection.execute("SELECT rowid,execution_id FROM executions WHERE rowid>? AND rowid<=? "
                                        + ("AND item_id=? " if item_id else "") + "ORDER BY rowid LIMIT 200",
                                        (last,maximum,item_id) if item_id else (last,maximum)).fetchall()
            if not rows:return
            for row in rows:
                last=row[0]
                yield self.get(row[1])

    def issue_token(self, ident, actor, hours=168):
        if actor.kind != "user" or type(hours) is not int or not 1 <= hours <= 720:
            raise PermissionError("Reporting access requires a user-approved duration")
        execution = self.get(ident)
        if execution["state"] in {"stopped", "accepted"}:
            raise PermissionError("Stopped execution cannot acquire new access")
        token = secrets.token_urlsafe(40)
        digest = hashlib.sha256(token.encode()).hexdigest()
        now = self.store.clock.now()
        with self.store.transaction() as connection:
            connection.execute(
                "INSERT INTO execution_tokens VALUES (?,?,?,NULL,?)",
                (digest, ident, (now + timedelta(hours=hours)).isoformat(), now.isoformat()),
            )
        return {"token": token, "execution_id": ident, "expires_at": (now + timedelta(hours=hours)).isoformat()}

    def authenticate(self, token):
        if not isinstance(token, str) or not 32 <= len(token) <= 200:
            raise PermissionError("Reporting capability required")
        digest = hashlib.sha256(token.encode()).hexdigest()
        with self.store.transaction() as connection:
            row = connection.execute("SELECT * FROM execution_tokens WHERE token_hash=?", (digest,)).fetchone()
        if not row or row["revoked_at"] or datetime.fromisoformat(row["expires_at"]) <= self.store.clock.now():
            raise PermissionError("Reporting capability is expired or revoked")
        if self.get(row["execution_id"])["state"] in {"stopped", "accepted"}:
            raise PermissionError("Execution has stopped")
        return row["execution_id"]

    def revoke(self, ident, actor):
        if actor.kind not in {"user", "main", "host"}:
            raise PermissionError("Only user control or the active secretary can revoke execution access")
        self.ledger._actor(actor)
        execution = self.get(ident)
        if actor.kind == "host":
            with self.store.transaction() as connection:
                pending = connection.execute("SELECT 1 FROM settings WHERE key=?",
                                             ("pending_item_stop:" + execution["item_id"],)).fetchone()
            if not pending or not self.ledger.record(execution["item_id"])["archived"]:
                raise PermissionError("Host revocation requires a persisted user deletion")
        with self.store.transaction() as connection:
            stamp = self.store.clock.now().isoformat()
            connection.execute(
                "UPDATE execution_tokens SET revoked_at=? WHERE execution_id=? AND revoked_at IS NULL",
                (stamp, ident),
            )
            connection.execute(
                "UPDATE executions SET state='stopped',updated_at=? WHERE execution_id=?", (stamp, ident)
            )
        events_of(self.store).record("execution_stop", execution=ident)

    def receive(self, ident, report):
        """Caller must authenticate the execution identity before entering this method."""
        parsed = ProgressReport.model_validate(report)
        now = self.store.clock.now()
        if parsed.occurred_at > now + timedelta(minutes=5):
            raise ValueError("Report timestamp is in the future")
        if any(not isinstance(ref, str) or len(ref) > 4000 for ref in parsed.evidence):
            raise ValueError("Invalid report evidence reference")
        body = parsed.model_dump(mode="json", exclude_none=True)
        digest = hashlib.sha256(encode(body).encode()).hexdigest()
        with self.store.transaction() as connection:
            execution = self.get(ident)
            if execution["state"] in {"stopped", "accepted"}:
                raise PermissionError("Stopped execution cannot publish progress")
            previous = connection.execute(
                "SELECT report_id,content_hash FROM execution_reports WHERE execution_id=? AND event_key=?",
                (ident, parsed.event_key),
            ).fetchone()
            if previous:
                if previous["content_hash"] != digest:
                    raise ValueError("Report event key has conflicting content")
                return {"report_id": previous["report_id"], "duplicate": True}
            if connection.execute(
                "SELECT 1 FROM execution_reports WHERE execution_id=? AND sequence=?",
                (ident, parsed.sequence),
            ).fetchone():
                raise ValueError("Report sequence has conflicting content")
            report_id = "report-" + str(uuid4())
            connection.execute(
                "INSERT INTO execution_reports VALUES (?,?,?,?,?,?,?,?,?)",
                (report_id, ident, parsed.event_key, digest, parsed.sequence, parsed.kind,
                 encode(body), parsed.occurred_at.isoformat(), now.isoformat()),
            )
            newer = parsed.sequence > execution["last_sequence"]
            if newer:
                state = {
                    "started": "running", "blocked": "blocked", "decision_needed": "waiting_user",
                    "result_ready": "result_ready", "stopped": "stopped",
                }.get(parsed.kind, "running")
                if parsed.kind == "turn_completed":
                    state = execution["state"] if execution["state"] in {"result_ready", "blocked", "waiting_user"} else "idle"
                connection.execute(
                    "UPDATE executions SET last_sequence=?,last_report_at=?,summary=?,state=?,updated_at=? "
                    "WHERE execution_id=?",
                    (parsed.sequence, now.isoformat(), parsed.summary, state, now.isoformat(), ident),
                )
                events_of(self.store).record("execution_report", execution=ident, kind=parsed.kind, state=state)
                if parsed.session_id:
                    locator = {**execution["locator"], "session_id": parsed.session_id}
                    connection.execute(
                        "UPDATE executions SET locator_json=? WHERE execution_id=?", (encode(locator), ident)
                    )
            event = RuntimeEvent(
                event_id=str(uuid4()), source="host", source_key="report:" + report_id,
                kind="execution.progress", goal_id="__office__",
                payload={"execution_id": ident, "item_id": execution["item_id"], "report_id": report_id,
                         "current": newer, "report": body, "untrusted": True},
                created_at=now,
            )
            self.store.ingest(event, ActorContext(kind="host", actor_id="execution-ingress"))
            record = self.ledger.record(execution["item_id"])
            self.ledger._write(
                connection, execution["item_id"], record["collection"],
                self._with_news(connection, record, parsed, report_id) if newer else record["data"],
                ActorContext(kind="host", actor_id="execution-ingress"), [report_id], kind="execution." + parsed.kind,
            )
        return {"report_id": report_id, "duplicate": False, "current": newer}

    def _with_news(self, connection, record, report, report_id):
        """The item's data with the report's words as its summary and next step, the moment the report arrives.

        User 2026-12-16: the secretary read a report within seconds and said so in chat, but the item kept an old next
        step for an hour and a half and an old summary for two weeks. The stage stays the secretary's and the user's:
        this never puts an item on the home page or takes it off."""
        data = record["data"]
        if (report.kind not in NEWS or record["collection"] != "items" or record["archived"]
                or data.get("stage") in {"completed", "cancelled"} or data.get("capture_only")):
            return data   # a done item's next step is its result
        if connection.execute("SELECT COUNT(*) FROM executions WHERE item_id=? AND state NOT IN ('accepted','stopped')",
                              (record["id"],)).fetchone()[0] > 1:
            return data   # two sessions would overwrite each other: the secretary puts them together
        data = {**data}
        first = not connection.execute(
            f"SELECT 1 FROM execution_reports r JOIN executions e ON e.execution_id=r.execution_id WHERE e.item_id=? "
            f"AND r.report_id<>? AND r.kind IN ({','.join('?' * len(NEWS))})", (record["id"], report_id, *NEWS)).fetchone()
        if first and data.get("summary"):
            data["brief"] = data["summary"]   # what the user agreed "done" means; progress must not wipe it
        data["summary"] = report.summary
        data["next_action"] = " ".join(report.next_action.split()) or data.get("next_action", "")
        return data

    def reports(self, ident, limit=100):
        self.get(ident)
        if not 1 <= limit <= 200:
            raise ValueError("Invalid report page")
        with self.store.transaction() as connection:
            rows = connection.execute(
                "SELECT report_id,body_json,received_at FROM execution_reports WHERE execution_id=? "
                "ORDER BY sequence DESC LIMIT ?", (ident, limit),
            ).fetchall()
        return [{"report_id": row["report_id"], "received_at": row["received_at"],
                 **json.loads(row["body_json"])} for row in rows]
