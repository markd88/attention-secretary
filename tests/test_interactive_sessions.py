"""Opening a session transfers a lease, not global permission or process ownership."""
import asyncio
import json
import os
from pathlib import Path

import pytest

from attention.agents.claude_code import ClaudeCodeAdapter
from attention.agents.interactive import InteractiveSessions
from attention.api.routes import create_app
from attention.contracts import ActorContext, ConnectionProfile, RunContext, RuntimeSettings
from test_secretary_runtime import attach, message, office, settle


USER = ActorContext(kind="user", actor_id="ui")


def prepared(office, case, with_session=True):
    attach(office, "delegate")
    message(office, "Investigate this")
    asyncio.run(settle(office))
    execution = office.executions.list()[0]
    adapter = ClaudeCodeAdapter(
        ConnectionProfile(profile_id="fixture", cli_path=Path("/usr/bin/true")),
        office.dispatcher, office.clock, RuntimeSettings(),
    )
    office.adapter = office.supervisor.adapter = adapter
    app = create_app(office, case.paths, RuntimeSettings())
    app.state.auth.bind_origin("http://127.0.0.1:8765")
    service = InteractiveSessions(office)
    result = service.prepare(execution["execution_id"], USER)
    ticket_path = Path(result["launch_path"]).with_suffix(".json")
    ticket = json.loads(ticket_path.read_text())
    if with_session:
        context = RunContext(goal_id=execution["execution_id"], run_id=result["run_id"], role="worker",
                             actor_id=execution["execution_id"], grant_id=execution["execution_id"], fence=1)
        session_path = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects/fixture/session-worker.jsonl"
        session_path.parent.mkdir(parents=True)
        session_path.write_text('{"type":"fixture"}\n')
    return service, result, ticket, execution


def test_opened_session_has_one_exclusive_private_launcher(office, case):
    service, result, ticket, execution = prepared(office, case)
    launcher = Path(result["launch_path"])
    assert launcher.exists()
    assert launcher.stat().st_mode & 0o077 == 0
    assert ticket["token"] not in launcher.read_text()
    with pytest.raises(ValueError, match="current execution"):
        service.prepare(execution["execution_id"], USER)
    asyncio.run(office.supervisor.request_stop(result["run_id"], "cancelled"))


def test_start_keeps_exact_session_and_cannot_reuse_ticket(office, case):
    service, result, ticket, execution = prepared(office, case)
    spec = service.start(ticket["token"], os.getpid())
    assert "--resume" in spec["argv"]
    assert spec["argv"][spec["argv"].index("--resume") + 1] == "session-worker"
    assert "-p" not in spec["argv"]
    assert "--output-format" not in spec["argv"]
    assert "--include-partial-messages" not in spec["argv"]
    with pytest.raises(PermissionError, match="consumed"):
        service.start(ticket["token"], os.getpid())
    asyncio.run(office.supervisor.reconcile())
    with office.store.transaction() as connection:
        assert connection.execute("SELECT state FROM runs WHERE run_id=?", (result["run_id"],)).fetchone()[0] == "running"
    asyncio.run(service.finish(ticket["token"], 0))
    with office.store.transaction() as connection:
        assert connection.execute("SELECT COUNT(*) FROM session_leases").fetchone()[0] == 0


def test_missing_owned_session_is_not_silently_replaced(office, case):
    service, result, ticket, execution = prepared(office, case, with_session=False)
    with pytest.raises(ValueError, match="session file"):
        service.start(ticket["token"], os.getpid())
    asyncio.run(office.supervisor.request_stop(result["run_id"], "cancelled"))


def test_report_token_is_not_an_interactive_launch_ticket(office, case):
    service, result, ticket, execution = prepared(office, case)
    grant = office.executions.issue_token(execution["execution_id"], USER)
    with pytest.raises(PermissionError, match="unknown"):
        service.start(grant["token"], os.getpid())
    asyncio.run(office.supervisor.request_stop(result["run_id"], "cancelled"))


def test_launcher_cannot_register_unrelated_local_process(office, case):
    service, result, ticket, execution = prepared(office, case)
    service.start(ticket["token"], os.getpid())
    with pytest.raises(PermissionError, match="owned"):
        service.started(ticket["token"], os.getpid())
    asyncio.run(service.finish(ticket["token"], 0))
