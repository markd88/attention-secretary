"""Managed finite runs, current-generation output and safe local recovery."""
from __future__ import annotations

import asyncio
from datetime import datetime
import json
import os
import signal
import subprocess
import sys
import ctypes
from uuid import uuid4

from attention.contracts import ActorContext, RunContext, RuntimeEvent
from attention.runtime.store import encode

TERMINAL = {"succeeded", "failed", "cancelled", "interrupted", "timed_out"}


def process_identity(pid: int) -> str | None:
    if sys.platform == "darwin":
        # proc_bsdinfo / PROC_PIDTBSDINFO from macOS sys/proc_info.h. /bin/ps is
        # setuid and cannot execute inside seatbelt, even with allow-default.
        class BsdInfo(ctypes.Structure):
            _fields_ = [(name, ctypes.c_uint32) for name in ("flags", "status", "xstatus", "pid", "ppid", "uid", "gid", "ruid", "rgid", "svuid", "svgid", "reserved")] + [
                ("comm", ctypes.c_char * 16), ("name", ctypes.c_char * 32)] + [
                (name, ctypes.c_uint32) for name in ("nfiles", "pgid", "jobc", "tdev", "tpgid", "nice")] + [
                ("start_sec", ctypes.c_uint64), ("start_usec", ctypes.c_uint64)]
        try:
            library = ctypes.CDLL("/usr/lib/libproc.dylib")
            query = library.proc_pidinfo
            query.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
            query.restype = ctypes.c_int
            info = BsdInfo()
            if query(pid, 3, 0, ctypes.byref(info), ctypes.sizeof(info)) != ctypes.sizeof(info) or info.pid != pid:
                return None
            return f"darwin:{info.uid}:{info.start_sec}:{info.start_usec}"
        except (OSError, AttributeError):
            return None
    try:
        result = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "uid=,lstart="], capture_output=True,
                                text=True, timeout=2, check=False)
        return result.stdout.strip() if result.returncode == 0 and result.stdout.strip() else None
    except (OSError, subprocess.TimeoutExpired):
        return None


class RunSupervisor:
    def __init__(self, store, repo, quota, policy, adapter, clock):
        self.store, self.repo, self.quota, self.policy, self.adapter, self.clock = store, repo, quota, policy, adapter, clock
        self.tasks = {}
        from attention.runtime.processes import ProcessRegistry
        self.process_registry = ProcessRegistry(store)
        if hasattr(adapter, "on_started"):
            adapter.on_started = self._register_cli

    async def _register_cli(self, run_id, process):
        self.process_registry.register(run_id, "cli", process.pid)

    def _start_allowed(self, request):
        from attention.lifecycle import stopped
        if getattr(self,"user_stopping",False) or stopped(self):
            return False
        with self.store.transaction() as connection:
            grant = connection.execute("SELECT * FROM task_grants WHERE grant_id=?", (request.grant_id,)).fetchone()
            goal = connection.execute("SELECT * FROM goal_contracts WHERE goal_id=?", (request.goal_id,)).fetchone()
        return bool(grant and goal and goal["state"] == "active" and not grant["revoked_at"]
                    and grant["goal_id"] == request.goal_id and goal["fence"] == request.fence == grant["fence"]
                    and (not grant["expires_at"] or datetime.fromisoformat(grant["expires_at"]) > self.clock.now()))

    async def start(self, request):
        if not self._start_allowed(request):
            raise PermissionError("Run lacks current goal authorization")
        verdict = self.quota.reserve(request)
        if verdict.verdict != "allow":
            from attention.runtime.quota import ReservationDenied
            raise ReservationDenied(verdict)
        context = RunContext(goal_id=request.goal_id, run_id=request.run_id,
                             actor_id="main" if request.role == "main" else request.worker_id,
                             role=request.role, grant_id=request.grant_id, fence=request.fence)
        with self.store.transaction() as connection:
            connection.execute("UPDATE runs SET state='running',started_at=? WHERE run_id=?",
                               (self.clock.now().isoformat(), request.run_id))
        if self.policy.check(context, "get_goal", {}).verdict != "allow":
            self._set_state(request.run_id, "failed")
            self.quota.release(request.run_id)
            raise PermissionError("Run failed the current policy")
        self.store.claim(request.input_event_ids, request.run_id)
        self.tasks[request.run_id] = asyncio.create_task(self._execute(request, context))
        return request.run_id

    def _set_state(self, run_id, state):
        with self.store.transaction() as connection:
            connection.execute("UPDATE runs SET state=?,ended_at=? WHERE run_id=?", (state, self.clock.now().isoformat(), run_id))

    def _current(self, context):
        return self.policy.check(context, "get_goal", {}).verdict == "allow"

    def _may_finish(self, context):
        # Successful verification closes a goal before its CLI emits the final result.
        # Permit only terminal reporting in that same still-owned generation, not new tools.
        with self.store.transaction() as connection:
            row = connection.execute("SELECT r.state,r.fence,g.fence AS goal_fence,g.state AS goal_state,t.revoked_at "
                                     "FROM runs r JOIN goal_contracts g ON r.goal_id=g.goal_id "
                                     "JOIN task_grants t ON r.grant_id=t.grant_id WHERE r.run_id=?", (context.run_id,)).fetchone()
        return bool(row and row["state"] == "running" and row["fence"] == row["goal_fence"] == context.fence
                    and row["goal_state"] == "closed" and not row["revoked_at"])

    async def _execute(self, request, context):
        final = None
        try:
            async for event in self.adapter.run(request, context):
                process = getattr(self.adapter, "processes", {}).get(request.run_id)
                if process:
                    identity = process_identity(process.pid)
                    with self.store.transaction() as connection:
                        connection.execute("UPDATE runs SET pid=?,pgid=?,process_identity=? WHERE run_id=?",
                                           (process.pid, process.pid, identity, request.run_id))
                if not self._current(context) and not (event.kind == "run.finished" and self._may_finish(context)):
                    historical = RuntimeEvent(event_id=str(uuid4()), source="host", source_key="stale:" + event.event_id,
                                              kind="run.stale_result", goal_id=request.goal_id, run_id=request.run_id,
                                              payload={"original_kind": event.kind, "fence": request.fence}, created_at=self.clock.now())
                    self.store.ingest(historical, ActorContext(kind="host", actor_id="supervisor", run_id=request.run_id))
                    continue
                self.store.ingest(event, ActorContext(kind=request.role, actor_id=context.actor_id, run_id=request.run_id))
                if event.payload.get("session_id"):
                    with self.store.transaction() as connection:
                        connection.execute("UPDATE runs SET session_id=? WHERE run_id=?", (event.payload["session_id"], request.run_id))
                        if request.role == "worker":
                            connection.execute("UPDATE worker_profiles SET session_id=? WHERE profile_id=?", (event.payload["session_id"], request.worker_id))
                if event.kind == "run.finished":
                    final = event
            if self._current(context) or self._may_finish(context):
                status = final.payload.get("status") if final else "failed"
                terminal = {"success": "succeeded", "cancelled": "cancelled", "timed_out": "timed_out"}.get(status, "failed")
                if status == "success":
                    with self.store.transaction() as connection:
                        pending = connection.execute("SELECT COUNT(*) FROM decisions WHERE goal_id=? AND state='pending'", (request.goal_id,)).fetchone()[0]
                        children = connection.execute("SELECT COUNT(*) FROM runs WHERE parent_run_id=? AND state IN ('queued','running')", (request.run_id,)).fetchone()[0]
                    if pending:
                        terminal = "waiting_user"
                    elif children:
                        terminal = "waiting_workers"
                self._set_state(request.run_id, terminal)
                self.store.finish_events(request.input_event_ids, request.run_id)
                if status=='success' and request.goal_id=='__office__':
                    try:facts=json.loads(request.purpose).get('inspection_facts')
                    except (ValueError,AttributeError):facts=None
                    if isinstance(facts,dict) and type(facts.get('cursor')) is int:
                        with self.store.transaction() as db:
                            row=db.execute("SELECT value_json FROM settings WHERE key='inspection_completed_cursor'").fetchone()
                            cursor=max(json.loads(row[0]) if row else 0,facts['cursor'])
                            db.execute("INSERT INTO settings VALUES ('inspection_completed_cursor',?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",(encode(cursor),))
        except asyncio.CancelledError:
            with self.store.transaction() as connection:
                row = connection.execute("SELECT state FROM runs WHERE run_id=?", (request.run_id,)).fetchone()
            if row and row[0] not in TERMINAL:
                self._set_state(request.run_id, "cancelled")
        except Exception as error:
            self._failure(request, error)
        finally:
            if await self.process_registry.stop_run(request.run_id):
                self.quota.release(request.run_id)
            self.tasks.pop(request.run_id, None)

    def _failure(self, request, error):
        from attention.goals.decisions import DecisionService
        from attention.delivery import DeliveryService
        allowed = self._start_allowed(request)
        self._set_state(request.run_id, "failed")
        with self.store.transaction() as connection:
            self.store.ingest(RuntimeEvent(
                event_id=str(uuid4()), source="host", source_key="failure:" + request.run_id,
                kind="run.failed", goal_id=request.goal_id, run_id=request.run_id,
                payload={"error_kind": type(error).__name__, "fence": request.fence},
                created_at=self.clock.now(),
            ), ActorContext(kind="host", actor_id="supervisor", run_id=request.run_id))
            connection.execute("UPDATE runs SET error_json=? WHERE run_id=?", (encode({"kind": type(error).__name__}), request.run_id))
            connection.execute("UPDATE inbox_events SET state='pending',claimed_by=NULL WHERE state='claimed' AND claimed_by=?", (request.run_id,))
            if not allowed:
                return
            key = f"automatic_retry:{request.goal_id}:{request.fence}"
            previous = connection.execute("SELECT value_json FROM settings WHERE key=?", (key,)).fetchone()
            count = json.loads(previous[0]) if previous else 0
            if isinstance(error, (OSError, TimeoutError)) and count < min(1, self.quota.settings.transient_retries):
                connection.execute("INSERT INTO settings(key,value_json) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json", (key, encode(count + 1)))
                event = RuntimeEvent(event_id=str(uuid4()), source="host", source_key="retry:" + request.run_id, kind="run.retry_requested",
                                     goal_id=request.goal_id, run_id=request.run_id, payload={"fence": request.fence, "retry_of": request.run_id}, created_at=self.clock.now())
                self.store.ingest(event, ActorContext(kind="host", actor_id="supervisor", run_id=request.run_id))
            else:
                decision_id = DecisionService(self.store).create(request.goal_id, "执行未完成，是否重试或调整任务？", {"kind": "run_failure", "run_id": request.run_id, "input_event_ids": request.input_event_ids})
                DeliveryService(self.store).enqueue(request.goal_id, {"kind": "decision", "text": "执行未完成，需要决定下一步。", "decision_id": decision_id}, "decision:" + decision_id)

    async def request_stop(self, run_id, reason):
        self._set_state(run_id, reason if reason in TERMINAL else "cancelled")
        await self.adapter.stop(run_id)
        if getattr(self, "command_runner", None):
            await self.command_runner.stop(run_id)
        with self.store.transaction() as connection:
            connection.execute("UPDATE inbox_events SET state='pending',claimed_by=NULL WHERE state='claimed' AND claimed_by=?", (run_id,))
        task = self.tasks.get(run_id)
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        if not await self.process_registry.stop_run(run_id):
            raise PermissionError("Owned subprocess has not stopped; reservation retained")
        self.quota.release(run_id)
        with self.store.transaction() as connection:
            connection.execute("DELETE FROM session_leases WHERE owner=?", (run_id,))

    async def pause_goal(self, goal_id):
        with self.store.transaction() as connection:
            connection.execute("UPDATE goal_contracts SET state='paused',fence=fence+1 WHERE goal_id=?", (goal_id,))
            goal = connection.execute("SELECT fence FROM goal_contracts WHERE goal_id=?", (goal_id,)).fetchone()
            connection.execute("UPDATE task_grants SET revoked_at=? WHERE goal_id=? AND revoked_at IS NULL", (self.clock.now().isoformat(), goal_id))
            rows = connection.execute("SELECT run_id FROM runs WHERE goal_id=? AND state IN ('queued','running')", (goal_id,)).fetchall()
            previous = self.store.get_checkpoint(goal_id)
            if goal and previous:
                self.store.put_checkpoint(goal_id, {**previous, "fence": goal[0], "paused": True})
        for row in rows:
            await self.request_stop(row[0], "cancelled")

    async def stop_all(self):
        """Stop owned current Runs without a persistent global pause mode."""
        with self.store.transaction() as connection:
            rows = connection.execute("SELECT run_id FROM runs WHERE state IN ('queued','running')").fetchall()
        run_ids={row[0] for row in rows} | self.process_registry.active_run_ids() | set(self.tasks)
        for run_id in run_ids:
            await self.request_stop(run_id, "interrupted")

    async def reconcile(self):
        interrupted = []
        with self.store.transaction() as connection:
            rows = list(connection.execute("SELECT * FROM runs WHERE state IN ('queued','running')").fetchall())
            present = {row["run_id"] for row in rows}
            for run_id in self.process_registry.active_run_ids() - present:
                row = connection.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
                if row:
                    rows.append(row)
        for row in rows:
            expired = row["lease_until"] and datetime.fromisoformat(row["lease_until"]) <= self.clock.now()
            with self.store.transaction() as connection:
                lease = connection.execute(
                    "SELECT * FROM session_leases WHERE owner=?", (row["run_id"],)
                ).fetchone()
            leased = bool(
                lease and datetime.fromisoformat(lease["expires_at"]) > self.clock.now()
                and (lease["pid"] is None or process_identity(lease["pid"]) == lease["process_identity"])
            )
            lost = row["run_id"] not in self.tasks and not leased
            if not expired and not lost:
                continue
            if row["run_id"] in self.tasks:
                await self.request_stop(row["run_id"], "interrupted")
            else:
                stopped = await self.process_registry.stop_run(row["run_id"])
                pid = row["pid"]
                if pid and row["process_identity"] and process_identity(pid) == row["process_identity"]:
                    stopped = await self.process_registry.terminate(dict(row)) and stopped
                if not stopped:
                    with self.store.transaction() as connection:
                        connection.execute("UPDATE runs SET error_json=? WHERE run_id=?", (encode({"kind":"owned_process_stop_blocked"}),row["run_id"]))
                    continue  # Keep the reservation; never overlap an unconfirmed orphan.
                self._set_state(row["run_id"], "interrupted")
                self.quota.release(row["run_id"])
            with self.store.transaction() as connection:
                connection.execute("UPDATE inbox_events SET state='pending',claimed_by=NULL WHERE state='claimed' AND claimed_by=?", (row["run_id"],))
                connection.execute("DELETE FROM session_leases WHERE owner=?", (row["run_id"],))
                self.store.ingest(RuntimeEvent(
                    event_id=str(uuid4()), source="host", source_key="interrupted:" + row["run_id"],
                    kind="run.interrupted", goal_id=row["goal_id"], run_id=row["run_id"],
                    payload={"fence": row["fence"]}, created_at=self.clock.now(),
                ), ActorContext(kind="host", actor_id="supervisor", run_id=row["run_id"]))
            interrupted.append(row["run_id"])
        return {"interrupted": interrupted}
