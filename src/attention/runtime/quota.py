"""Durable capacity reservations: one secretary run, bounded workers, one writer per workspace.

There is deliberately no daily or cost-based run limit. Timeouts, turn limits and concurrency remain.
"""
from __future__ import annotations

from datetime import timedelta, timezone

from attention.contracts import ActionCheck, RunRequest
from attention.runtime.store import encode

UTC = timezone.utc
CAPACITY_KEY = "capacity"


class ReservationDenied(PermissionError):
    def __init__(self, check):
        super().__init__(check.reason)
        self.reason = "capacity_busy"


class QuotaGate:
    def __init__(self, store, settings, clock):
        self.store, self.settings, self.clock = store, settings, clock

    def reserve(self, request: RunRequest, user_initiated: bool = False) -> ActionCheck:
        """user_initiated: an executor the user opened or talks to does not use the secretary's own capacity."""
        cwd = str(request.cwd.resolve())
        # Two workers must not write into the same place; that place is the run's write root, else its cwd.
        root = str((request.write_root or request.cwd).resolve())
        with self.store.transaction() as connection:
            previous = connection.execute("SELECT q.*,r.goal_id,r.grant_id FROM quota_reservations q JOIN runs r USING(run_id) WHERE run_id=?",
                                          (request.run_id,)).fetchone()
            if previous:
                held_role = "worker" if previous["role"] == "worker_user" else previous["role"]
                valid = (previous["released_at"] is None and held_role == request.role and previous["cwd"] == root
                         and previous["goal_id"] == request.goal_id and previous["grant_id"] == request.grant_id)
                return ActionCheck(verdict="allow" if valid else "deny", reason="Existing reservation" if valid else "Run identity already consumed")
            active = connection.execute("SELECT role,cwd FROM quota_reservations WHERE released_at IS NULL").fetchall()
            if request.role == "main" and any(row["role"] == "main" for row in active):
                return ActionCheck(verdict="deny", reason="Chief inference is already active")
            workers = [row for row in active if row["role"] in ("worker", "worker_user")]
            secretary_run = [row for row in workers if row["role"] == "worker"]
            if request.role == "worker" and ((not user_initiated and len(secretary_run) >= self.settings.worker_limit)
                                             or any(row["cwd"] == root for row in workers)):
                return ActionCheck(verdict="deny", reason="Worker capacity or write-root already reserved")
            now = self.clock.now().astimezone(UTC)
            connection.execute("INSERT INTO runs(run_id,goal_id,role,worker_id,parent_run_id,grant_id,fence,state,session_id,cwd,purpose,"
                               "profile_id,input_event_ids_json,created_at,lease_until) VALUES (?,?,?,?,?,?,?,'queued',?,?,?,?,?,?,?)",
                               (request.run_id, request.goal_id, request.role, request.worker_id, request.parent_run_id,
                                request.grant_id, request.fence, request.session_id, cwd, request.purpose, request.profile_id,
                                encode(request.input_event_ids), now.isoformat(), (now + timedelta(seconds=self.settings.run_timeout_seconds)).isoformat()))
            connection.execute("INSERT INTO quota_reservations(run_id,quota_key,role,cwd,reserved_at) VALUES (?,?,?,?,?)",
                               (request.run_id, CAPACITY_KEY, "worker_user" if user_initiated and request.role == "worker" else request.role,
                                root, now.isoformat()))
            return ActionCheck(verdict="allow", reason="Durable run reservation")

    def mark_user_held(self, run_id: str) -> None:
        """The user stepped into this executor: it no longer counts against the secretary's own limit."""
        with self.store.transaction() as connection:
            connection.execute("UPDATE quota_reservations SET role='worker_user' WHERE run_id=? AND role='worker' "
                               "AND released_at IS NULL", (run_id,))

    def release(self, run_id: str) -> None:
        with self.store.transaction() as connection:
            connection.execute("UPDATE quota_reservations SET released_at=COALESCE(released_at,?) WHERE run_id=?",
                               (self.clock.now().isoformat(), run_id))
