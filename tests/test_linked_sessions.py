"""Taking over a session the user started elsewhere: link it to a todo, then reopen it with the user's own config."""
import asyncio
import json
import re
import sys
import time

import pytest

from attention.api.routes import create_app
from attention.contracts import ActorContext, ConnectionProfile, RunContext, RuntimeSettings
from attention.daemon import build_host
from attention.runtime.inbox import Inbox

USER = ActorContext(kind="user", actor_id="ui")
SESSION = "f101295b-16d3-49b0-87ba-5723114cbad1"
FAKE = r'''
import json, os, sys
print("ARGV=" + json.dumps(sys.argv[1:]), flush=True)
print("CONFIG=" + os.environ.get("CLAUDE_CONFIG_DIR", ""), flush=True)
print("CWD=" + os.getcwd(), flush=True)
for line in sys.stdin:
    print("echo: " + line.strip(), flush=True)
'''


@pytest.fixture
def office(case, tmp_path):
    script = tmp_path / "fake-claude"
    script.write_text("#!" + sys.executable + " -I\n" + FAKE)
    script.chmod(0o700)
    user_claude = tmp_path / "user-home" / ".claude"
    work = tmp_path / "user-work"
    work.mkdir(parents=True)
    transcript = user_claude / "projects" / "-user-work" / (SESSION + ".jsonl")
    transcript.parent.mkdir(parents=True)
    transcript.write_text(json.dumps({"type": "summary", "sessionId": SESSION}) + "\n"
                          + json.dumps({"type": "user", "cwd": str(work), "sessionId": SESSION}) + "\n")
    host = build_host(case.paths, RuntimeSettings(),
                      ConnectionProfile(profile_id="p1", cli_path=script, model=None, host_env={}))
    host.terminals.user_claude_dir = user_claude
    host.terminals.startup_grace = 0
    app = create_app(host, case.paths, RuntimeSettings())
    app.state.auth.bind_origin("http://127.0.0.1:8765")
    host._ensure_secretary()
    with host.store.transaction() as connection:
        connection.execute(
            "INSERT INTO runs(run_id,goal_id,role,grant_id,fence,state,cwd,purpose,profile_id,input_event_ids_json,created_at) "
            "VALUES ('r-main','__office__','main','__office__',1,'running','/tmp','t','p','[]',?)", (host.clock.now().isoformat(),))
    context = RunContext(goal_id="__office__", run_id="r-main", actor_id="main", role="main", grant_id="__office__", fence=1)
    ref = Inbox(host.store).receive_user_message("take over " + SESSION, USER)
    item = host.ledger.create_item({"title": "CPT 选校"}, USER, [ref])
    yield host, context, item, work
    host.terminals.close_now()
    host.store.close()


def link(host, context, item, session=SESSION):
    return asyncio.run(host.dispatcher.call(context, "link_session", {"item_id": item["id"], "session_id": session}))


def screen(host, key):
    return host.terminals.read(key, 0)["data"].decode("utf-8", "replace")


def test_linking_records_the_session_and_its_working_directory(office):
    host, context, item, work = office
    result = link(host, context, item)
    assert result["status"] == "ok", result
    execution = host.executions.get(result["result"]["execution_id"])
    assert execution["item_id"] == item["id"] and execution["mode"] == "external"
    assert execution["locator"] == {"session_id": SESSION, "workspace": str(work)}
    assert execution["capabilities"]["user_session"] is True
    assert link(host, context, item)["result"]["execution_id"] == execution["execution_id"]  # idempotent


def test_unknown_session_cannot_be_linked(office):
    host, context, item, work = office
    for bad in ("00000000-0000-0000-0000-000000000000", "../../etc/passwd"):
        with pytest.raises(ValueError):
            link(host, context, item, bad)


def test_user_reopens_the_linked_session_with_their_own_config(office):
    host, context, item, work = office
    execution_id = link(host, context, item)["result"]["execution_id"]
    asyncio.run(host.reopen_execution_terminal(USER, execution_id))
    end = time.time() + 10
    # Wait for the whole CWD line: on a slow CI Mac "CWD=" can arrive before the rest of the path.
    while time.time() < end and not re.search(r"CWD=[^\r\n]*[\r\n]", screen(host, execution_id)):
        host.terminals.poll()
        time.sleep(0.05)
    text = screen(host, execution_id)
    argv = json.loads(text.split("ARGV=")[1].splitlines()[0])
    assert argv[argv.index("--resume") + 1] == SESSION
    assert "--permission-mode" not in argv and "--system-prompt-file" not in argv  # the user's own session, unchanged
    assert text.split("CONFIG=")[1].splitlines()[0] == str(host.terminals.user_claude_dir)
    assert text.split("CWD=")[1].splitlines()[0].endswith("user-work")
    with pytest.raises(PermissionError):
        asyncio.run(host.reopen_execution_terminal(ActorContext(kind="main", actor_id="main", run_id="r-main"), execution_id))
