"""Each task has at most one Claude session, shared by the secretary's executor and the user's "去推进"."""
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
    opened = []

    class Tab:
        def __init__(self, key, request, message):
            self.key, self.request, self.queue, self.run_id = key, request, ([message] if message else []), request.run_id

    tabs = {}

    def fake_open(key, title, request, first_message=None, user_initiated=False):
        tabs[key] = Tab(key, request, first_message)
        opened.append((key, request, first_message, user_initiated))
        return tabs[key]
    host.terminals.open = fake_open
    host.terminals.get = lambda key: tabs.get(key)
    host.terminals.available = lambda: True
    host.tools_available = lambda: {"claude": True, "codex": False}   # not the real Mac's tools
    secretary = RunContext(goal_id="__office__", run_id="r-main", actor_id="main", role="main", grant_id="__office__", fence=1)
    yield host, secretary, opened, tabs
    host.store.close()


def item(host, title="结账页", **fields):
    ref = Inbox(host.store).receive_user_message(title, USER)
    return host.ledger.create_item({"title": title, **fields}, USER, [ref])


def dispatch(host, secretary, ident, objective="继续调研"):
    return asyncio.run(host.dispatcher.call(secretary, "create_execution", {"item_id": ident, "objective": objective, "expected_outcome": "结论", "requested_by": Inbox(host.store).receive_user_message("去做吧", USER)}))


def test_user_and_secretary_share_one_session(office):
    host, secretary, opened, tabs = office
    task = item(host, next_action="比较三家供应商")
    first = asyncio.run(host.open_task_session(USER, task["id"]))
    assert first["created"] and len(opened) == 1
    key, request, message, user_initiated = opened[0]
    assert user_initiated and message[0] == "📋 推进：结账页" and "比较三家供应商" in message[1]
    result = dispatch(host, secretary, task["id"])
    assert result["status"] == "ok" and result["result"]["reused"]
    assert result["result"]["execution"]["execution_id"] == first["terminal"]   # the same session, not a second one
    assert [e["execution_id"] for e in host.executions.iter_all(task["id"]) if e["state"] != "stopped"] == [first["terminal"]]


def test_taking_over_a_users_session_retires_the_old_one(office, private_claude_config):
    host, secretary, opened, tabs = office
    task = item(host)
    dispatched = dispatch(host, secretary, task["id"])["result"]["execution"]["execution_id"]
    session = "f101295b-16d3-49b0-87ba-5723114cbad1"
    work = private_claude_config.parent / "work"
    work.mkdir(exist_ok=True)
    transcript = private_claude_config / "projects" / "-work" / (session + ".jsonl")
    transcript.parent.mkdir(parents=True)
    transcript.write_text(json.dumps({"type": "user", "cwd": str(work), "sessionId": session}) + "\n")
    linked = asyncio.run(host.dispatcher.call(secretary, "link_session", {"item_id": task["id"], "session_id": session}))
    assert linked["status"] == "ok"
    assert host.executions.get(dispatched)["state"] == "stopped"
    assert host._task_session(task["id"])["capabilities"]["user_session"]


def test_a_project_folder_added_later_moves_the_session_into_the_project(office, tmp_path):
    host, secretary, opened, tabs = office
    task = item(host)
    old = dispatch(host, secretary, task["id"])["result"]["execution"]["execution_id"]
    with host.store.transaction() as connection:
        connection.execute("UPDATE executions SET summary='已经比较了两家' WHERE execution_id=?", (old,))
    project = tmp_path / "shop"
    project.mkdir()
    fresh = host.ledger.item(task["id"])
    host.ledger.update_item(task["id"], {"project_dir": str(project)}, fresh["revision"], USER, [task["id"]])
    moved = asyncio.run(host.open_task_session(USER, task["id"]))
    assert moved["created"] and moved["terminal"] != old
    assert host.executions.get(old)["state"] == "stopped"
    request, message = opened[-1][1], opened[-1][2]
    assert request.project and request.cwd == project.resolve() and "已经比较了两家" in message[1]


def test_a_taken_over_session_gets_the_reporting_tool_once_the_user_opens_it(office, private_claude_config):
    """The user's own session, linked to a task, can tell the secretary about milestones; access comes from the user opening it."""
    host, secretary, opened, tabs = office
    task = item(host)
    session = "f101295b-16d3-49b0-87ba-5723114cbad1"
    work = private_claude_config.parent / "work"
    work.mkdir(exist_ok=True)
    transcript = private_claude_config / "projects" / "-work" / (session + ".jsonl")
    transcript.parent.mkdir(parents=True)
    transcript.write_text(json.dumps({"type": "user", "cwd": str(work), "sessionId": session}) + "\n")
    assert asyncio.run(host.dispatcher.call(secretary, "link_session", {"item_id": task["id"], "session_id": session}))["status"] == "ok"
    linked = host._task_session(task["id"])
    reporting = []
    host.terminals.open_user_session = lambda key, title, sid, workspace, reporting=None: reporting_seen(reporting)
    def reporting_seen(value):
        reporting.append(value)
    host._open_user_session(linked)                       # the secretary opening it: no access issued on its own
    assert reporting == [None]
    asyncio.run(host.open_task_session(USER, task["id"])) # the user's "去推进": access issued, tool attached
    mcp = reporting[-1]
    assert mcp is not None and json.loads(mcp.read_text())["mcpServers"]["secretary_reporter"]
    host._open_user_session(linked)                       # later the secretary may reuse the user's unexpired access
    assert reporting[-1] == mcp
