"""Real scoped filesystem and command tools; worker input cannot become Host control."""
import asyncio
import json
from pathlib import Path
import sys

import pytest

from conftest import component
from test_authorization import setup_goal
from secretary_host import make_host


def worker_tools(case, store):
    item = setup_goal(case, store, role="worker")
    with store.transaction() as connection:
        body = json.loads(connection.execute("SELECT contract_json FROM goal_contracts WHERE goal_id='g1'").fetchone()[0])
        body["task_kind"] = "code"
        connection.execute("UPDATE goal_contracts SET contract_json=? WHERE goal_id='g1'", (json.dumps(body),))
        connection.execute("UPDATE runs SET cwd=? WHERE run_id='r1'", (str(item.workspace),))
    tools = component("attention.agents.worker_tools").WorkerTools(item.policy, store, case.paths)
    return item, tools


def test_worker_reads_and_writes_only_its_scope(case, store):
    item, tools = worker_tools(case, store)
    path = item.workspace / "nested/example.py"
    tools.write_file(item.context, str(path), "print('fixture')\n")
    assert tools.read_file(item.context, str(path)) == "print('fixture')\n"
    with pytest.raises(PermissionError):
        tools.write_file(item.context, str(case.outside), "corrupt")
    assert case.repo.ledger.item("t-research")["stage"] == "planned"


def test_worker_symlink_cannot_escape_declared_scope(case, store):
    item, tools = worker_tools(case, store)
    link = item.workspace / "linked"
    link.symlink_to(case.outside.parent, target_is_directory=True)
    with pytest.raises((ValueError, PermissionError)):
        tools.write_file(item.context, str(link / "plan.md"), "corrupt")
    assert case.repo.ledger.item("t-research")["stage"] == "planned"


def test_code_worker_command_runs_under_real_sandbox(case, store):
    item, tools = worker_tools(case, store)
    result = asyncio.run(tools.run_command(item.context, [sys.executable, "-I", "-c", "print('isolated')"], str(item.workspace), 5))
    assert result["returncode"] == 0
    assert result["stdout"].strip() == "isolated"


def test_research_worker_cannot_request_code_command(case, store):
    item, tools = worker_tools(case, store)
    with store.transaction() as connection:
        body = json.loads(connection.execute("SELECT contract_json FROM goal_contracts WHERE goal_id='g1'").fetchone()[0])
        body["task_kind"] = "research"
        connection.execute("UPDATE goal_contracts SET contract_json=? WHERE goal_id='g1'", (json.dumps(body),))
    with pytest.raises(PermissionError):
        asyncio.run(tools.run_command(item.context, [sys.executable, "-c", "pass"], str(item.workspace), 5))


def test_stopping_worker_stops_its_host_owned_command(case, store):
    item, tools = worker_tools(case, store)
    from attention.daemon import UnconfiguredAdapter
    from attention.runtime.quota import QuotaGate
    from attention.runtime.supervisor import RunSupervisor
    from attention.contracts import RuntimeSettings
    supervisor = RunSupervisor(store, case.repo, QuotaGate(store, RuntimeSettings(), case.clock), item.policy, UnconfiguredAdapter(), case.clock)
    supervisor.command_runner = tools.commands
    async def exercise():
        task = asyncio.create_task(tools.run_command(item.context, [sys.executable, "-I", "-c", "from pathlib import Path; import time; Path('ready').write_text('yes'); time.sleep(1)"], str(item.workspace), 5))
        try:
            for _ in range(100):
                if (item.workspace / "ready").exists():
                    break
                await asyncio.sleep(.01)
            assert (item.workspace / "ready").exists()
            await supervisor.stop_all()
            result = await task
            assert result["status"] == "cancelled"
            assert result["returncode"] != 0
        finally:
            await asyncio.gather(task, return_exceptions=True)
    asyncio.run(exercise())


def test_cli_control_storage_stays_off_limits_even_when_granted(case, store):
    """Even a grant that names the Host's CLI folder cannot open it: the policy refuses protected storage."""
    from attention.contracts import GoalContract, RunContext
    from factories import grant_goal
    item = setup_goal(case, store)
    secret = case.paths.root_dir / "cli"
    secret.mkdir()
    goal = GoalContract(goal_id="g-cli",task_id="t-code",objective="Read",criteria=[{"id":"read","kind":"citations"}],task_kind="research",read_roots=[secret])
    _, grant = grant_goal(store, goal, {"actions":["read_file"]})
    with store.transaction() as connection:
        connection.execute("INSERT INTO runs(run_id,goal_id,role,grant_id,fence,state) VALUES ('r-cli','g-cli','main',?,1,'running')",(grant,))
    context = RunContext(goal_id="g-cli",run_id="r-cli",actor_id="main",role="main",grant_id=grant,fence=1)
    check = item.policy.check(context, "read_file", {"path": str(secret / "token")})
    assert check.verdict == "deny" and check.reason == "Control/credential storage is protected"