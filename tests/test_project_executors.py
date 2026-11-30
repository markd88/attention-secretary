"""A task with a project folder gets an executor that starts in that folder like the user's own `claude` there."""
import asyncio
import json
from pathlib import Path

import pytest

from attention.contracts import ActorContext, ConnectionProfile, RunContext, RuntimeEvent, RuntimeSettings
from attention.daemon import build_host
from attention.runtime.inbox import Inbox

USER = ActorContext(kind="user", actor_id="ui")


@pytest.fixture
def office(case, tmp_path):
    host = build_host(case.paths, RuntimeSettings(), ConnectionProfile(profile_id="terminal", cli_path=Path("/usr/bin/true")))
    host._ensure_secretary()
    with host.store.transaction() as connection:
        connection.execute(
            "INSERT INTO runs(run_id,goal_id,role,grant_id,fence,state,cwd,purpose,profile_id,input_event_ids_json,created_at) "
            "VALUES ('r-main','__office__','main','__office__',1,'running','/tmp','t','p','[]',?)", (host.clock.now().isoformat(),))
    project = tmp_path / "code" / "shop-app"
    project.mkdir(parents=True)
    yield host, RunContext(goal_id="__office__", run_id="r-main", actor_id="main", role="main", grant_id="__office__", fence=1), project
    host.store.close()


def said(host, text):
    event = RuntimeEvent(event_id="typed-" + str(abs(hash(text))), source="user", source_key="typed:" + text, kind="user.typed",
                         payload={"text": text, "terminal": "secretary"}, created_at=host.clock.now())
    return host.store.ingest(event, ActorContext(kind="user", actor_id="terminal:secretary"))


def test_project_folder_is_set_only_on_the_users_word(office):
    host, context, project = office
    ref = Inbox(host.store).receive_user_message("做结账页", USER)
    item = host.ledger.create_item({"title": "结账页"}, USER, [ref])
    secretary = ActorContext(kind="main", actor_id="main", run_id="r-main")
    with pytest.raises(PermissionError, match="project folder"):
        host.ledger.update_item(item["id"], {"project_dir": str(project)}, item["revision"], secretary, [item["id"]])
    with pytest.raises(ValueError, match="does not exist"):
        host.ledger.update_item(item["id"], {"project_dir": str(project / "nope")}, item["revision"], USER, [ref])
    word = said(host, f"这个任务在 {project} 里做")
    updated = host.ledger.update_item(item["id"], {"project_dir": str(project)}, item["revision"], secretary, [word])
    assert updated["project_dir"] == str(project.resolve())


def test_project_executor_starts_in_the_project_like_the_users_terminal(office):
    host, context, project = office
    ref = Inbox(host.store).receive_user_message("做结账页", USER)
    item = host.ledger.create_item({"title": "结账页", "project_dir": str(project)}, USER, [ref])
    opened = {}

    def fake_open(key, title, request, first_message=None, user_initiated=False):
        opened.update(key=key, request=request, message=first_message)
        return type("T", (), {"run_id": request.run_id})()
    host.terminals.open = fake_open
    host.terminals.available = lambda: True
    result = asyncio.run(host.dispatcher.call(context, "create_execution", {
        "item_id": item["id"], "objective": "实现结账页", "expected_outcome": "可以下单", "requested_by": Inbox(host.store).receive_user_message("去做吧", USER)}))
    assert result["status"] == "ok", result
    request = opened["request"]
    assert request.project and request.cwd == project.resolve() and request.write_root == project.resolve()
    line, note = opened["message"]
    assert line == "📋 秘书：结账页" and "实现结账页" in note   # one short line on screen, the brief as hidden context
    run = RunContext(goal_id=request.goal_id, run_id=request.run_id, actor_id=request.worker_id, role="worker",
                     grant_id=request.grant_id, fence=request.fence)
    host.adapter.dispatcher.endpoint = {"origin": "http://127.0.0.1:9", "capability": "c"}
    spec = host.adapter.build_launch(request, run)
    argv = spec.argv
    assert "--setting-sources" not in argv          # the project's and the user's settings, CLAUDE.md, Skills all load
    assert "--permission-mode" not in argv          # the user's own permission settings: confirmations show in the tab
    assert "--strict-mcp-config" not in argv        # the project's .mcp.json and the user's MCP servers stay
    assert "--system-prompt-file" not in argv and "--append-system-prompt" in argv  # Claude's own prompt, plus a note
    assert "CLAUDE_CODE_DISABLE_AUTO_MEMORY" not in spec.env
    assert spec.cwd == project.resolve()
    tools = json.loads(Path(argv[argv.index("--mcp-config") + 1]).read_text())["mcpServers"]
    assert len(tools) == 1                          # only Attention's reporting tools are added


def test_taking_over_a_session_records_its_folder(office, private_claude_config):
    host, context, project = office
    session = "f101295b-16d3-49b0-87ba-5723114cbad1"
    transcript = private_claude_config / "projects" / "-code-shop-app" / (session + ".jsonl")
    transcript.parent.mkdir(parents=True)
    transcript.write_text(json.dumps({"type": "user", "cwd": str(project), "sessionId": session}) + "\n")
    ref = Inbox(host.store).receive_user_message("接管这个会话", USER)
    item = host.ledger.create_item({"title": "结账页"}, USER, [ref])
    assert asyncio.run(host.dispatcher.call(context, "link_session", {"item_id": item["id"], "session_id": session}))["status"] == "ok"
    assert host.ledger.item(item["id"])["project_dir"] == str(project.resolve())
