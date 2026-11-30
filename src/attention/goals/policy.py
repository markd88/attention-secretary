"""Host policy: a model tool call is never authority to mint or expand a grant."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path

from attention.contracts import ActionCheck, RunContext
from attention.goals.pools import protected_roots

EXTERNAL_WRITES = {"send_message", "send_email", "submit_form", "submit_reimbursement", "git_push", "git_commit", "merge", "deploy"}
FORBIDDEN_CONTROL = {"enroll_pool", "approve_decision", "change_quota", "grant_permission", "edit_policy", "spawn_process"}
MAIN_ONLY = {"dispatch_worker", "call_registered_agent", "update_task", "get_overview"}


class Policy:
    def __init__(self, repo, store):
        self.repo, self.store = repo, store

    @staticmethod
    def deny(reason: str) -> ActionCheck:
        return ActionCheck(verdict="deny", reason=reason)

    def check(self, context: RunContext, action: str, arguments: dict) -> ActionCheck:
        from attention.lifecycle import stopped
        if stopped(self):return self.deny("Background work was explicitly stopped")
        action = {"save_draft": "save_artifact"}.get(action, action)
        if action in EXTERNAL_WRITES or action in FORBIDDEN_CONTROL:
            return self.deny("Action is disabled in this release or belongs to user control")
        with self.store.transaction() as connection:
            grant = connection.execute("SELECT * FROM task_grants WHERE grant_id=?", (context.grant_id,)).fetchone()
            goal = connection.execute("SELECT * FROM goal_contracts WHERE goal_id=?", (context.goal_id,)).fetchone()
            run = connection.execute("SELECT * FROM runs WHERE run_id=?", (context.run_id,)).fetchone()
            pool = connection.execute("SELECT state FROM task_pools WHERE pool_id=?", (grant["pool_id"],)).fetchone() if grant else None
        if not grant or not goal or not run or not pool or pool["state"] != "active":
            return self.deny("No current registered goal/run/grant")
        if goal["task_id"] != "__office__" and self.repo.ledger.item(goal["task_id"])["stage"] in {"completed", "cancelled"}:
            return self.deny("Canonical task is no longer active")
        if grant["revoked_at"] or goal["state"] != "active" or run["state"] != "running":
            return self.deny("Goal/run or grant is no longer active")
        if grant["goal_id"] != context.goal_id or run["goal_id"] != context.goal_id or run["grant_id"] != context.grant_id:
            return self.deny("Authority belongs to another goal")
        if context.fence != grant["fence"] or context.fence != goal["fence"] or context.fence != run["fence"]:
            return self.deny("Superseded goal generation")
        if context.role != run["role"] or (context.role == "worker" and context.actor_id != run["worker_id"]):
            return self.deny("Authority belongs to another worker")
        if grant["expires_at"] and datetime.fromisoformat(grant["expires_at"]) <= self.store.clock.now():
            return self.deny("Grant expired")
        if arguments.get("goal_id", context.goal_id) != context.goal_id:
            return self.deny("Tool target is outside this goal")
        scope = json.loads(grant["scope_json"])
        if action in MAIN_ONLY and context.role != "main":
            return self.deny("Workers cannot change global plans or delegate")
        if action not in scope["actions"] and action not in {"get_goal", "request_decision", "read_artifact"}:
            return self.deny("Undeclared action")
        if action in {"read_file", "write_file", "run_command"}:
            target = arguments.get("cwd" if action == "run_command" else "path")
            if not isinstance(target, str):
                return self.deny("File/command target missing")
            path = Path(target).resolve()
            roots = scope["read_roots" if action == "read_file" else "write_roots"]
            if not any(path.is_relative_to(Path(root).resolve()) for root in roots):
                return self.deny("Target escapes granted roots")
            if any(path == root.resolve() or path.is_relative_to(root.resolve()) for root in protected_roots(self.repo, self.store)):
                return self.deny("Control/credential storage is protected")
            if path.name == ".env" or path.name.startswith(".env."):
                return self.deny("Credential material is not a default task resource")
        return ActionCheck(verdict="allow", reason="Current goal-bound authorization")
