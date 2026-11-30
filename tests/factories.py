"""Hand-authored test records; never reads the user's live plan."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path


def evidence(source: str = "synthetic fixture") -> list[dict]:
    return [{"fields": [], "kind": "documented", "source": source}]


def fixture_records() -> list[tuple[str, dict]]:
    """One workstream, two items in it and a dated event."""
    def item(ident: str, title: str) -> dict:
        return {"id": ident, "title": title, "kind": "task", "stage": "planned", "summary": "", "next_action": "",
                "project_id": "w-demo", "capture_only": False, "deadline": None, "project_dir": None}

    research = item("t-research", "Research public projects")
    research["deadline"] = {
        "kind": "relative", "event_id": "e-start", "offset": 10,
        "unit": "calendar_days", "strength": "hard", "rule": "10 calendar days after actual start",
    }
    code = item("t-code", "Improve example code")
    return [
        ("workstreams", {"id": "w-demo", "title": "Example work", "goal": None, "status": "active",
                         "window": None, "deadline": None, "milestone_task_ids": [], "evidence": evidence()}),
        ("items", research), ("items", code),
        ("events", {"id": "e-start", "title": "Actual start",
                    "planned": {"start": "2026-12-07", "end": "2026-12-07", "kind": "confirmed"},
                    "occurred_on": None, "evidence": evidence()}),
    ]


def seed(target):
    """Write the fixture records into a store (or a host's store) once; returns what it was given."""
    from attention.business.ledger import Ledger
    from attention.contracts import ActorContext
    store = getattr(target, "store", target)
    ledger, actor = Ledger(store), ActorContext(kind="host", actor_id="fixture")
    with store.transaction() as connection:
        for collection, body in fixture_records():
            if not connection.execute("SELECT 1 FROM business_records WHERE id=?", (body["id"],)).fetchone():
                ledger._write(connection, body["id"], collection, body, actor, ["fixture"], kind="imported")
    return target


def set_task(store, ident: str, **fields) -> None:
    """Change a seeded item's fields directly, bypassing the ledger's checks."""
    import json as _json
    with store.transaction() as connection:
        body = _json.loads(connection.execute("SELECT body_json FROM business_records WHERE id=?", (ident,)).fetchone()[0])
        connection.execute("UPDATE business_records SET body_json=? WHERE id=?", (_json.dumps({**body, **fields}), ident))


def grant_goal(store, contract, rule: dict, approved_by: str = "ui") -> tuple[str, str]:
    """Register a goal with an active pool and a grant scoped to it, as the Host does when it starts an execution."""
    from uuid import uuid4
    from attention.runtime.store import encode
    now = datetime(2026, 11, 20, 12, tzinfo=timezone.utc).isoformat()
    pool_id, grant_id = str(uuid4()), str(uuid4())
    scope = {"actions": rule["actions"], "read_roots": [str(p.resolve()) for p in contract.read_roots],
             "write_roots": [str(p.resolve()) for p in contract.write_roots], "source_hosts": contract.source_hosts}
    with store.transaction() as connection:
        connection.execute("INSERT INTO task_pools(pool_id,rule_json,approved_by,approved_at) VALUES (?,?,?,?)",
                           (pool_id, encode(rule), approved_by, now))
        if not connection.execute("SELECT 1 FROM goal_contracts WHERE goal_id=?", (contract.goal_id,)).fetchone():
            connection.execute("INSERT INTO goal_contracts(goal_id,task_id,contract_json,state,fence,created_at) "
                               "VALUES (?,?,?,'active',1,?)",
                               (contract.goal_id, contract.task_id,
                                encode(contract.model_dump(mode="json", exclude={"activation_state"})), now))
        connection.execute("INSERT INTO task_grants(grant_id,goal_id,pool_id,fence,scope_json,issued_by,issued_at) "
                           "VALUES (?,?,?,1,?,?,?)", (grant_id, contract.goal_id, pool_id, encode(scope), approved_by, now))
    return pool_id, grant_id


def new_event(kind: str, goal_id: str | None = None, run_id: str | None = None,
              source_key: str | None = None, sequence: int | None = None,
              payload: dict | None = None):
    from uuid import uuid4
    from attention.contracts import RuntimeEvent
    ident = str(uuid4())
    prefix = kind.split(".", 1)[0]
    source = prefix if prefix in {"user", "worker", "agent", "timer"} else "host"
    return RuntimeEvent(event_id=ident, source=source, source_key=source_key or ident, kind=kind,
                        goal_id=goal_id, run_id=run_id, sequence=sequence, payload=payload or {},
                        created_at=datetime(2026, 11, 20, 12, tzinfo=timezone.utc))


class FakeClock:
    def __init__(self, now: datetime | None = None):
        self._now = now or datetime(2026, 11, 20, 12, tzinfo=timezone.utc)
        self._monotonic = 0.0

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._monotonic

    def advance(self, seconds: float) -> None:
        self._now += timedelta(seconds=seconds)
        self._monotonic += seconds

    def jump_wall(self, to: datetime) -> None:
        self._now = to
