"""User-opened managed sessions with exclusive leases and owned process registration."""
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import secrets
import shlex
import subprocess
import sys
from uuid import uuid4

from attention.agents.connections import connection_kit, private_json
from attention.contracts import ActorContext, RunContext, RunRequest, RuntimeEvent
from attention.runtime.store import encode
from attention.runtime.supervisor import process_identity


class InteractiveSessions:
    def __init__(self, host):
        self.host = host

    def prepare(self, execution_id, actor):
        if actor.kind != "user":
            raise PermissionError("Opening an interactive session requires user control")
        execution = self.host.executions.get(execution_id)
        if execution["mode"] != "managed" or execution["tool"] != "claude":
            raise ValueError("This connector has no managed interactive session")
        if not hasattr(self.host.adapter, "build_launch"):
            raise ValueError("The selected engine cannot open interactive sessions")
        if execution["state"] == "stopped":
            raise PermissionError("This execution was stopped")
        session_id = execution["locator"].get("session_id")
        if not session_id:
            raise ValueError("Wait for the first execution turn to establish a session")
        now = self.host.clock.now()
        with self.host.store.transaction() as connection:
            if connection.execute(
                "SELECT 1 FROM runs WHERE goal_id=? AND state IN ('queued','running')", (execution_id,)
            ).fetchone():
                raise ValueError("Wait for the current execution turn before opening this session")
            grant = connection.execute(
                "SELECT * FROM task_grants WHERE goal_id=? AND revoked_at IS NULL ORDER BY rowid DESC LIMIT 1",
                (execution_id,),
            ).fetchone()
            if not grant:
                raise PermissionError("Execution authority is unavailable")
            request = RunRequest(
                run_id=str(uuid4()), goal_id=execution_id, role="worker", worker_id=execution_id,
                cwd=Path(execution["locator"]["workspace"]), grant_id=grant["grant_id"],
                fence=grant["fence"], input_event_ids=[], purpose="User-opened continuation of the registered execution",
                profile_id=getattr(self.host.adapter.profile, "profile_id", "current"), session_id=session_id,
            )
            if not self.host.supervisor._start_allowed(request):
                raise PermissionError("Execution authorization is no longer current")
            gate = self.host.supervisor.quota.reserve(request)
            if gate.verdict != "allow":
                raise ValueError(gate.reason)
            token = secrets.token_urlsafe(40)
            key = "interactive:" + hashlib.sha256(token.encode()).hexdigest()
            value = {
                "request": request.model_dump(mode="json"), "actor": actor.model_dump(mode="json"),
                "expires_at": (now + timedelta(seconds=60)).isoformat(), "started": False,
            }
            connection.execute("INSERT INTO settings VALUES (?,?)", (key, encode(value)))
            connection.execute(
                "INSERT INTO session_leases(session_key,owner,expires_at) VALUES (?,?,?)",
                ("execution:" + execution_id, request.run_id, value["expires_at"]),
            )
        root = self.host.artifacts.paths.root_dir.resolve()
        directory = root / "runtime" / "interactive"
        ticket = directory / (request.run_id + ".json")
        private_json(ticket, {"token": token, "endpoint_file": str(root / "runtime" / "reporting-endpoint.json"),
                             "execution_id": execution_id})
        command = [sys.executable, "interactive", "--ticket", str(ticket)] if getattr(sys, "frozen", False) else [
            sys.executable, "-I", str(Path(__file__).with_name("interactive_client.py")), "--ticket", str(ticket)
        ]
        launcher = directory / (request.run_id + ".command")
        with launcher.open("x", encoding="utf-8") as stream:
            stream.write("#!/bin/sh\nexec " + shlex.join(command) + "\n")
        launcher.chmod(0o700)
        return {"launch_path": str(launcher), "command": shlex.join(command), "run_id": request.run_id}

    def _ticket(self, token):
        if not isinstance(token, str) or not 32 <= len(token) <= 200:
            raise PermissionError("Interactive ticket is invalid")
        key = "interactive:" + hashlib.sha256(token.encode()).hexdigest()
        with self.host.store.transaction() as connection:
            row = connection.execute("SELECT value_json FROM settings WHERE key=?", (key,)).fetchone()
        if not row:
            raise PermissionError("Interactive ticket is unknown")
        value = json.loads(row[0])
        if datetime.fromisoformat(value["expires_at"]) <= self.host.clock.now():
            raise PermissionError("Interactive ticket expired")
        return key, value, RunRequest.model_validate(value["request"])

    def start(self, token, launcher_pid):
        key, value, request = self._ticket(token)
        if value["started"]:
            raise PermissionError("Interactive ticket was already consumed")
        identity = process_identity(launcher_pid)
        if type(launcher_pid) is not int or launcher_pid <= 0 or not identity:
            raise ValueError("Interactive launcher is not a live local process")
        if sys.platform == "darwin" and not identity.startswith(f"darwin:{os.getuid()}:"):
            raise PermissionError("Interactive launcher belongs to another user")
        context = RunContext(
            goal_id=request.goal_id, run_id=request.run_id, actor_id=request.worker_id,
            role="worker", grant_id=request.grant_id, fence=request.fence,
        )
        with self.host.store.transaction() as connection:
            connection.execute("UPDATE runs SET state='running',started_at=? WHERE run_id=?",
                               (self.host.clock.now().isoformat(), request.run_id))
            if self.host.policy.check(context, "get_goal", {}).verdict != "allow":
                raise PermissionError("Interactive execution is no longer authorized")
            spec = self.host.adapter.build_launch(request, context)
            if "--resume" not in spec.argv:
                raise ValueError("The owned session file is missing; cannot silently open a different session")
            kit = connection_kit(self.host, request.goal_id, ActorContext.model_validate(value["actor"]))
            settings_path = Path(spec.argv[spec.argv.index("--settings") + 1])
            settings = json.loads(settings_path.read_text())
            settings["hooks"] = json.loads(Path(kit["hooks_path"]).read_text())["hooks"]
            private_json(settings_path, settings)
            # The regular bound Host tools remain available; hooks use a separate report capability.
            argv = []
            skip = False
            for part in spec.argv:
                if skip:
                    skip = False
                    continue
                if part in {"--output-format", "--max-turns"}:
                    skip = True
                elif part not in {"-p", "--verbose", "--include-partial-messages"}:
                    argv.append(part)
            value.update(started=True, launcher_pid=launcher_pid, launcher_identity=identity,
                         expires_at=(self.host.clock.now() + timedelta(seconds=self.host.supervisor.quota.settings.run_timeout_seconds)).isoformat())
            connection.execute("UPDATE settings SET value_json=? WHERE key=?", (encode(value), key))
            connection.execute(
                "UPDATE session_leases SET expires_at=?,pid=?,process_identity=? WHERE owner=?",
                (value["expires_at"], launcher_pid, identity, request.run_id),
            )
        return {"argv": argv, "cwd": str(spec.cwd), "env": spec.env, "run_id": request.run_id}

    def started(self, token, pid):
        key, value, request = self._ticket(token)
        if not value["started"] or process_identity(value["launcher_pid"]) != value["launcher_identity"]:
            raise PermissionError("Interactive launcher ownership changed")
        if type(pid) is not int or pid <= 0:
            raise ValueError("Invalid interactive process")
        parent = subprocess.run(
            ["/bin/ps", "-p", str(pid), "-o", "ppid="], capture_output=True, text=True, timeout=3
        )
        if parent.returncode or parent.stdout.strip() != str(value["launcher_pid"]):
            raise PermissionError("Interactive engine is not owned by this launcher")
        self.host.supervisor.process_registry.register(request.run_id, "cli", pid)
        with self.host.store.transaction() as connection:
            connection.execute(
                "UPDATE runs SET pid=?,pgid=?,process_identity=? WHERE run_id=?",
                (pid, pid, process_identity(pid), request.run_id),
            )
        return {"registered": True}

    async def finish(self, token, exit_code):
        key, value, request = self._ticket(token)
        context = RunContext(goal_id=request.goal_id, run_id=request.run_id, role="worker",
                             actor_id=request.worker_id, grant_id=request.grant_id, fence=request.fence)
        if self.host.policy.check(context, "get_goal", {}).verdict == "allow":
            event = RuntimeEvent(
                event_id=str(uuid4()), source="worker", source_key=request.run_id + ":interactive-end",
                kind="run.finished", goal_id=request.goal_id, run_id=request.run_id,
                payload={"status": "success" if exit_code == 0 else "failed", "session_id": request.session_id,
                         "result": "Interactive execution ended. Use the structured progress reports for current business status.",
                         "fence": request.fence}, created_at=self.host.clock.now(),
            )
            self.host.store.ingest(event, ActorContext(kind="worker", actor_id=request.worker_id, run_id=request.run_id))
            self.host.supervisor._set_state(request.run_id, "succeeded" if exit_code == 0 else "failed")
        if await self.host.supervisor.process_registry.stop_run(request.run_id):
            self.host.supervisor.quota.release(request.run_id)
        with self.host.store.transaction() as connection:
            connection.execute("DELETE FROM session_leases WHERE owner=?", (request.run_id,))
            connection.execute("DELETE FROM settings WHERE key=?", (key,))
        return {"finished": True}
