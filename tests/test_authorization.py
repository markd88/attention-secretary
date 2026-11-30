"""Breaks caught: implicit activation, scope expansion, stale approvals and forged user authority."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from conftest import component
from attention.contracts import ActorContext

USER = ActorContext(kind="user", actor_id="ui", run_id=None)
WORKER = ActorContext(kind="worker", actor_id="w1", run_id="r1")


def setup_goal(case, store, role="main"):
    from factories import grant_goal, seed
    seed(store)
    models = component("attention.contracts")
    workspace = case.paths.workspace_root() / "g1"
    workspace.mkdir(parents=True)
    rule = {"task_kinds": ["research", "code"], "read_roots": [str(workspace)],
            "write_roots": [str(workspace)], "source_hosts": ["example.org"],
            "actions": ["read_file", "write_file", "save_artifact", "save_checkpoint", "dispatch_worker", "run_command", "update_task"]}
    contract = models.GoalContract(goal_id="g1", task_id="t-research", objective="Research public projects",
                                   criteria=[{"id": "sources", "description": "Source-backed findings"}],
                                   input_refs=[], task_kind="research", read_roots=[workspace], write_roots=[workspace],
                                   source_hosts=["example.org"], activation_state="active")
    pool_id, grant_id = grant_goal(store, contract, rule)
    actor_id = "main" if role == "main" else "w1"
    with store.transaction() as connection:
        connection.execute("INSERT INTO runs(run_id,goal_id,role,worker_id,grant_id,fence,state) VALUES (?,?,?,?,?,1,'running')",
                           ("r1", "g1", role, "w1" if role == "worker" else None, grant_id))
    context = models.RunContext(goal_id="g1", run_id="r1", actor_id=actor_id, role=role, grant_id=grant_id, fence=1)
    policy = component("attention.goals.policy").Policy(case.repo, store)
    return SimpleNamespace(pool_id=pool_id, contract=contract, grant_id=grant_id,
                           context=context, policy=policy, workspace=workspace)





def test_derived_grant_is_goal_bound(case, store):
    item = setup_goal(case, store)
    assert item.policy.check(item.context, "save_checkpoint", {}).verdict == "allow"
    wrong = item.context.model_copy(update={"goal_id": "another-goal"})
    assert item.policy.check(wrong, "save_checkpoint", {}).verdict == "deny"


def test_worker_cannot_approve(case, store):
    decisions = component("attention.goals.decisions").DecisionService(store)
    ident = decisions.create("g1", "Approve?", {"action": "test"})
    with pytest.raises(PermissionError):
        decisions.resolve(ident, {"approved": True}, WORKER, "anything")


def test_external_write_disabled_even_with_grant(case, store):
    item = setup_goal(case, store)
    assert item.policy.check(item.context, "send_message", {"to": "someone"}).verdict == "deny"
    assert item.policy.check(item.context, "submit_reimbursement", {}).verdict == "deny"


def test_stale_decision_hash_rejected(store):
    decisions = component("attention.goals.decisions").DecisionService(store)
    ident = decisions.create("g1", "Approve?", {"action": "old"})
    with pytest.raises(ValueError):
        decisions.resolve(ident, {"approved": True}, USER, "incorrect")
    with store.transaction() as connection:
        assert connection.execute("SELECT state FROM decisions WHERE decision_id=?", (ident,)).fetchone()[0] == "pending"


def test_decision_reply_is_durable_and_idempotent(store):
    decisions = component("attention.goals.decisions").DecisionService(store)
    ident = decisions.create("g1", "Choose", {"kind": "clarification"})
    with store.transaction() as connection:
        digest = connection.execute("SELECT payload_hash FROM decisions WHERE decision_id=?", (ident,)).fetchone()[0]
    first = decisions.resolve(ident, {"text": "option A"}, USER, digest)
    second = decisions.resolve(ident, {"text": "option A"}, USER, digest)
    assert first.event_id == second.event_id
    assert first.source == "user"
    assert len(store.pending("g1")) == 1




def test_revoked_grant_blocks_tools(case, store):
    item = setup_goal(case, store)
    with store.transaction() as connection:
        connection.execute("UPDATE task_grants SET revoked_at='2026-11-20T12:00:00+00:00' WHERE grant_id=?", (item.grant_id,))
    assert item.policy.check(item.context, "read_file", {"path": str(item.workspace / "note")}).verdict == "deny"


def test_path_traversal_and_symlink_escape_blocked(case, store):
    item = setup_goal(case, store)
    outside = case.root / "outside"
    outside.write_text("private")
    link = item.workspace / "link"
    link.symlink_to(outside)
    assert item.policy.check(item.context, "read_file", {"path": str(link)}).verdict == "deny"
    assert item.policy.check(item.context, "write_file", {"path": str(item.workspace / ".." / "outside")}).verdict == "deny"
    assert item.policy.check(item.context, "write_file", {"path": str(item.workspace / "result")}).verdict == "allow"



def test_worker_cannot_spawn_hidden_subagents(case, store):
    item = setup_goal(case, store, role="worker")
    assert item.policy.check(item.context, "dispatch_worker", {}).verdict == "deny"
    assert item.policy.check(item.context, "unknown_tool", {}).verdict == "deny"


def test_stale_fence_blocks_tools(case, store):
    item = setup_goal(case, store)
    with store.transaction() as connection:
        connection.execute("UPDATE goal_contracts SET fence=2 WHERE goal_id='g1'")
    assert item.policy.check(item.context, "save_checkpoint", {}).verdict == "deny"



def test_expired_grant_denies_operation(case, store):
    item = setup_goal(case, store)
    with store.transaction() as connection:
        connection.execute("UPDATE task_grants SET expires_at='2026-11-19T12:00:00+00:00' WHERE grant_id=?", (item.grant_id,))
    assert item.policy.check(item.context, "read_file", {"path": str(item.workspace / "file")}).verdict == "deny"


def test_finished_or_cancelled_task_stops_its_goal(case, store):
    """A task the user finished or cancelled takes its execution's authority with it."""
    from factories import set_task
    item = setup_goal(case, store)
    assert item.policy.check(item.context, "save_checkpoint", {}).verdict == "allow"
    for stage in ("completed", "cancelled"):
        set_task(store, "t-research", stage=stage)
        assert item.policy.check(item.context, "save_checkpoint", {}).reason == "Canonical task is no longer active"
    set_task(store, "t-research", stage="in_progress")
    assert item.policy.check(item.context, "save_checkpoint", {}).verdict == "allow"


def test_protected_paths_stay_protected(case, store):
    """The Host's own storage is off limits even inside a granted folder."""
    item = setup_goal(case, store)
    protected = {path.resolve() for path in component("attention.goals.pools").protected_roots(case.repo, store)}
    assert case.paths.database_path().parent.resolve() in protected
    assert (case.paths.root_dir / "commands").resolve() in protected and (case.paths.root_dir / "cli").resolve() in protected
