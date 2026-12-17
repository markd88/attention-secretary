"""Every agent is a Claude session in a Host-owned terminal; the Host types queued events into idle sessions."""
import asyncio
from datetime import timedelta
import json
import re
from pathlib import Path
import sys
import time

import pytest

from attention.agents.terminals import SECRETARY
from attention.api.routes import create_app
from attention.contracts import ActorContext, ConnectionProfile, RunContext, RuntimeSettings
from attention.daemon import SystemClock, build_host
from attention.runtime.inbox import Inbox

USER = ActorContext(kind="user", actor_id="ui")

# Behaves like interactive Claude Code: echoes each submitted line, then runs the configured Stop hook.
FAKE_CLAUDE = r'''
import json, subprocess, sys
args = sys.argv[1:]
if args == ["--version"]:
    print("2.1.0 (Claude Code)"); sys.exit(0)
settings = json.load(open(args[args.index("--settings") + 1]))
session = args[args.index("--resume") + 1] if "--resume" in args else "fresh-" + args[args.index("--settings") + 1][-40:-20]
print("READY argv=" + json.dumps(args), flush=True)
import os, pathlib
print("AUTOUPDATER=" + os.environ.get("DISABLE_AUTOUPDATER", "on"), flush=True)
record = pathlib.Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / "fake" / (session + ".jsonl")
record.parent.mkdir(parents=True, exist_ok=True)
record.touch()
for line in sys.stdin:
    for group in settings.get("hooks", {}).get("UserPromptSubmit", []):
        for hook in group["hooks"]:
            prompt = line.replace("\x1b[200~", "").replace("\x1b[201~", "").strip()
            subprocess.run(hook["command"], shell=True, input=json.dumps({"session_id": session, "hook_event_name": "UserPromptSubmit", "prompt": prompt}), text=True)
    print("echo: " + line.strip(), flush=True)
    if "CODEXFAIL" in line:   # Codex reports a failed turn only on screen
        print("■ unexpected status 503 Service Unavailable", flush=True); continue
    ended = "StopFailure" if "FAILTURN" in line else "Stop"   # FAILTURN: the model service fails this turn
    for group in settings.get("hooks", {}).get(ended, []):
        for hook in group["hooks"]:
            subprocess.run(hook["command"], shell=True, input=json.dumps({"session_id": session, "hook_event_name": ended, "error": "API Error: Connection error"}), text=True)
'''


class Later(SystemClock):
    def __init__(self):
        self.offset = timedelta()

    def now(self):
        return super().now() + self.offset


@pytest.fixture
def office(case, tmp_path):
    script = tmp_path / "fake-claude"
    script.write_text("#!" + sys.executable + " -I\n" + FAKE_CLAUDE)
    script.chmod(0o700)
    profile = ConnectionProfile(profile_id="p1", cli_path=script, model=None, host_env={})
    host = build_host(case.paths, RuntimeSettings(), profile)
    # Tests here set off a routine check by moving the clock 31 minutes: the old 30-minute timer, whatever the hour.
    from attention.inspection_schedule import ScheduleConfig
    host.inspection_schedule.configure(ScheduleConfig(mode="ordinary"))
    clock = Later()
    host.clock = host.timers.clock = host.supervisor.clock = host.supervisor.quota.clock = host.availability.clock = clock
    host.terminals.startup_grace = 0
    host.terminals.typing_grace = 1.0
    app = create_app(host, case.paths, RuntimeSettings())
    app.state.auth.bind_origin("http://127.0.0.1:8765")
    yield host, clock
    host.terminals.close_now()
    host.store.close()


def screen(host, key=SECRETARY):
    return host.terminals.read(key, 0)["data"].decode("utf-8", "replace")


def wait_for(predicate, host, seconds=30):   # generous: CI Macs can be slow
    end = time.time() + seconds
    while time.time() < end:
        host.terminals.poll()
        # As the Host loop does: keep offering queued text; terminals accept it once their first screen settles.
        asyncio.run(host.terminals.deliver_queued())
        if predicate():
            return True
        time.sleep(0.05)
    return False


def tick(host):
    asyncio.run(host.tick())


def test_hook_log_compaction_keeps_inflight_and_uncertain_receipts(office):
    from types import SimpleNamespace
    host,clock=office
    path=host.artifacts.paths.root_dir/"runtime"/"test-hook.jsonl"
    path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b" "*(2*1024*1024+1));path.chmod(0o600)
    terminal=SimpleNamespace(hook_file=path,hook_offset=path.stat().st_size,inflight=["pending"],delivery_id=None,awaiting_submit=False)
    host.terminals._compact_hook_log(terminal)
    assert path.stat().st_size>2*1024*1024
    terminal.inflight=[]
    with host.store.transaction() as connection:
        connection.execute("INSERT INTO settings VALUES ('terminal_delivery:test',?)",(json.dumps({"hook_file":str(path),"phase":"uncertain"}),))
    host.terminals._compact_hook_log(terminal);assert path.stat().st_size>2*1024*1024
    with host.store.transaction() as connection:connection.execute("DELETE FROM settings WHERE key='terminal_delivery:test'")
    host.terminals._compact_hook_log(terminal)
    assert path.stat().st_size==0 and terminal.hook_offset==0
    assert path.stat().st_mode & 0o077==0
    path.write_bytes(b"{\"hook_event_name\":\"Stop\"}\n");assert path.read_text().endswith("\n")


def test_settings_restart_waits_for_unsent_draft_trust_and_inflight(office):
    from types import SimpleNamespace
    host,clock=office;terminated=[]
    terminal=SimpleNamespace(idle=True,queue=[],inflight=[],awaiting_submit=False,user_draft_pending=True,
                             awaiting_trust=False,last_user_input=time.time()-10000,opened_at=10,
                             process=SimpleNamespace(terminate=lambda:terminated.append(True)))
    host.terminals.get=lambda key:terminal
    host._restart_pending=True
    host._restart_when_idle();assert terminated==[] and host._restart_pending
    terminal.user_draft_pending=False;terminal.awaiting_trust=True
    host._restart_when_idle();assert terminated==[] and host._restart_pending
    terminal.awaiting_trust=False;terminal.inflight=['delivery']
    host._restart_when_idle();assert terminated==[] and host._restart_pending
    terminal.inflight=[];host._restart_when_idle()
    assert terminated==[True] and not host._restart_pending


def test_unsent_user_draft_blocks_host_injection_even_after_typing_grace(office):
    host,clock=office;tick(host)
    assert wait_for(lambda:'READY' in screen(host),host)
    terminal=host.terminals.get(SECRETARY)
    host.terminals.write(USER,SECRETARY,b'half written draft')
    terminal.last_user_input-=600
    assert not host.terminals.can_inject(SECRETARY)
    host.terminals.write(USER,SECRETARY,b'\r')
    assert wait_for(lambda:not terminal.user_draft_pending,host)


def test_a_sent_message_is_not_an_unsent_draft_again_after_leaving_the_page(office):
    # The user sends the secretary a message, the turn starts, then they switch to another page: the terminal gets a
    # focus report. That is not typing, and the message already went out, so nothing is held back for a draft.
    host,clock=office;tick(host)
    assert wait_for(lambda:'READY' in screen(host),host)
    terminal=host.terminals.get(SECRETARY)
    host.terminals.write(USER,SECRETARY,b'update the dso item\r')
    assert wait_for(lambda:not terminal.user_draft_pending,host)   # the turn started
    host.terminals.write(USER,SECRETARY,b'\x1b[O')                 # focus left the terminal
    assert not terminal.user_draft_pending
    assert next(t for t in host.terminals.listing() if t["key"]==SECRETARY)["user_typing"] is False


def test_the_window_hears_about_typed_words_not_the_wait_after_enter(office):
    host,clock=office;tick(host)
    assert wait_for(lambda:'READY' in screen(host),host)
    row=lambda:next(t for t in host.terminals.listing() if t["key"]==SECRETARY)
    host.terminals.write(USER,SECRETARY,b'half a thought')
    assert row()["user_typing"] is True and row()["user_draft_pending"] is True
    host.terminals.get(SECRETARY).draft="";host.terminals.get(SECRETARY).submitted_at=time.time()  # just pressed Enter
    host.terminals.get(SECRETARY).user_draft_pending=True
    assert row()["user_typing"] is False and row()["user_draft_pending"] is True   # Host still waits, window says nothing


def test_trust_question_waits_for_the_user_and_is_not_a_message(office):
    host, clock = office
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    terminal = host.terminals.get(SECRETARY)
    # Claude 2.1.x draws the question with cursor moves between words; spaces and escapes are ignored.
    host.terminals._observe(terminal, b"\x1b[1mQuick\x1b[1Csafety\x1b[1Ccheck:\x1b[0m Is this a project")
    host.terminals._observe(terminal, b"\r\n\x1b[32m> 1. Yes, I trust this folder\x1b[0m")
    assert terminal.awaiting_trust
    assert not host.terminals.can_inject(SECRETARY)
    assert host.terminals.listing()[0]["awaiting_trust"] is True
    host.terminals.write(USER, SECRETARY, b"\r")  # the user answers the question
    assert terminal.awaiting_trust is False and not terminal.prompted  # still a fresh session, not a sent message


def test_secretary_is_resident_in_a_terminal_and_resumes_its_session(office):
    host, clock = office
    with host.store.transaction() as connection:
        connection.execute("UPDATE secretary_sessions SET session_id='sec-123' WHERE secretary_id='personal'")
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    argv = json.loads(screen(host).split("READY argv=")[1].splitlines()[0])
    assert "-p" not in argv and "--output-format" not in argv and "--max-turns" not in argv
    # Folder trust is the user's answer in the tab; Attention never edits a Claude config file to skip it.
    assert not list(host.artifacts.paths.root_dir.rglob(".claude.json"))
    settings = json.loads(Path(argv[argv.index("--settings") + 1]).read_text())
    assert settings["skipDangerousModePermissionPrompt"] is True and "Stop" in settings["hooks"]
    host.terminals.write(USER, SECRETARY, b"hello\r")
    assert wait_for(lambda: "echo: hello" in screen(host), host)
    assert wait_for(lambda: host.terminals.get(SECRETARY).idle, host)


def test_events_are_typed_into_the_idle_secretary_instead_of_a_background_run(office):
    host, clock = office
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    host.terminals.write(USER, SECRETARY, b"first\r")
    assert wait_for(lambda: host.terminals.get(SECRETARY).idle, host)
    host.terminals.get(SECRETARY).last_user_input -= 10
    clock.offset = timedelta(minutes=31)
    tick(host)
    assert host.supervisor.tasks == {}
    assert wait_for(lambda: "例行检查" in screen(host).split("echo: first")[-1], host)  # one short line on screen

    def unfinished():
        with host.store.transaction() as connection:
            return connection.execute(
                "SELECT COUNT(*) FROM inbox_events WHERE source='timer' AND state IN ('pending','claimed')"
            ).fetchone()[0]
    assert wait_for(lambda: unfinished() == 0, host)


def test_periodic_delivery_contains_bounded_host_inspection_facts(office):
    host,clock=office
    tick(host);assert wait_for(lambda: "READY" in screen(host),host)
    terminal=host.terminals.get(SECRETARY)
    terminal.idle=True;terminal.prompted=True;terminal.last_user_input=0
    from attention.goals.secretary import PERIODIC_PURPOSE
    from attention.contracts import RuntimeEvent
    event=RuntimeEvent(event_id="inspection-test",source="timer",source_key="inspection-test",kind="timer.due",goal_id="__office__",payload={"purpose":PERIODIC_PURPOSE},created_at=clock.now())
    host.store.ingest(event,ActorContext(kind="host",actor_id="scheduler"))
    notes=[]
    async def capture(key,line,ids,note):notes.append(note)
    host.terminals.inject=capture
    from attention.memory import MOVED
    host.memory.path("now").write_text(MOVED["zh"] + "\n- 旧\n")
    asyncio.run(host._deliver_to_terminal([event]))
    assert "now.md 是从旧记录搬来的" in notes[0] and "about-me.md" not in notes[0]   # asked to tidy it, once it is needed
    assert "Inspection facts" in notes[0] and '"open_items"' in notes[0]
    assert "not user authorization" in notes[0]


def test_typed_events_return_to_the_queue_if_the_terminal_dies_before_confirming(office):
    host, clock = office
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    terminal = host.terminals.get(SECRETARY)
    ref = Inbox(host.store).receive_user_message("from a channel", USER)
    host.store.claim([ref], "terminal")
    terminal.inflight.append(ref)  # typed in, Stop hook not seen yet
    host.terminals.close_now(SECRETARY)
    with host.store.transaction() as connection:
        assert connection.execute("SELECT state FROM inbox_events WHERE event_id=?", (ref,)).fetchone()[0] == "pending"


def test_nothing_is_typed_while_the_user_is_typing(office):
    host, clock = office
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    host.terminals.write(USER, SECRETARY, b"draft without enter")
    Inbox(host.store).receive_user_message("from a channel", USER)
    tick(host)
    time.sleep(0.2)
    host.terminals.poll()
    assert "Host" not in screen(host)
    with host.store.transaction() as connection:
        assert connection.execute("SELECT state FROM inbox_events WHERE kind='user.message'").fetchone()[0] == "pending"


def test_terminal_outlives_run_timeout_and_close_releases_and_records_session(office):
    host, clock = office
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    host.terminals.write(USER, SECRETARY, b"hi\r")
    assert wait_for(lambda: host.terminals.get(SECRETARY).idle, host)
    clock.offset = timedelta(minutes=45)
    host.terminals.poll()
    asyncio.run(host.supervisor.reconcile())
    assert host.terminals.get(SECRETARY) is not None
    host.terminals.close_now(SECRETARY)
    assert host.terminals.get(SECRETARY) is None
    with host.store.transaction() as connection:
        assert connection.execute("SELECT COUNT(*) FROM quota_reservations WHERE released_at IS NULL").fetchone()[0] == 0
        assert connection.execute("SELECT session_id FROM secretary_sessions").fetchone()[0].startswith("fresh-")


def test_the_user_cannot_close_the_resident_secretary(office):
    host, clock = office
    tick(host)
    assert wait_for(lambda: host.terminals.get(SECRETARY) is not None, host)
    with pytest.raises(ValueError):
        host.terminals.close(USER, SECRETARY)
    assert host.terminals.get(SECRETARY) is not None


def typed(host):
    with host.store.transaction() as connection:
        rows = connection.execute("SELECT payload_json,state,actor_kind FROM inbox_events WHERE kind='user.typed'").fetchall()
    return [(json.loads(row["payload_json"])["text"], row["state"], row["actor_kind"]) for row in rows]


def test_what_the_user_types_is_kept_as_their_word_but_host_text_is_not(office):
    host, clock = office
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    host.terminals.write(USER, SECRETARY, "周报交了\r".encode())
    assert wait_for(lambda: typed(host) == [("周报交了", "processed", "user")], host)
    assert wait_for(lambda: host.terminals.get(SECRETARY).idle, host)
    host.terminals.get(SECRETARY).last_user_input -= 10
    clock.offset = timedelta(minutes=31)  # a scheduled check is typed in by the Host
    tick(host)
    assert wait_for(lambda: "例行检查" in screen(host).split("echo: 周报交了")[-1], host)
    assert wait_for(lambda: host.terminals.get(SECRETARY).idle, host)
    assert typed(host) == [("周报交了", "processed", "user")]


def test_user_emoji_prompt_is_not_discarded_as_a_host_message(office):
    host, clock = office
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    host.terminals.write(USER, SECRETARY, "📬 我自己补充的要求\r".encode())
    assert wait_for(lambda: typed(host) == [("📬 我自己补充的要求", "processed", "user")], host)


def test_user_input_invalidates_unsubmitted_host_note(office):
    from attention.agents.terminals import _pending_note
    host, clock = office
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    terminal = host.terminals.get(SECRETARY)
    terminal.host_delivery_id = _pending_note(terminal, "📬 same-line", "host-only details")
    terminal.injected = ["📬 same-line"]
    terminal.awaiting_submit = True
    host.terminals.write(USER, SECRETARY, "📬 same-line\r".encode())
    assert not terminal.hook_file.with_suffix(".pending.json").exists()
    assert terminal.awaiting_submit is False
    assert wait_for(lambda: typed(host) == [("📬 same-line", "processed", "user")], host)


def test_unknown_hook_does_not_finish_a_turn(office):
    host, clock = office
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    terminal = host.terminals.get(SECRETARY)
    terminal.idle = False
    before = terminal.turns
    with open(terminal.hook_file, "a") as stream:
        stream.write(json.dumps({"hook_event_name": "OtherHook", "session_id": "wrong"}) + "\n")
    host.terminals._read_hooks(terminal)
    assert terminal.idle is False and terminal.turns == before
    assert terminal.session_id != "wrong"


def test_a_background_notice_starts_a_turn_without_touching_what_the_user_is_typing(office):
    """Claude Code goes on by itself when a background command finishes; a message without text is still the user's."""
    host, clock = office
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    terminal = host.terminals.get(SECRETARY)
    def submit(prompt):
        terminal.idle, terminal.user_draft_pending = True, True
        with open(terminal.hook_file, "a") as stream:
            stream.write(json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": prompt}) + "\n")
        host.terminals._read_hooks(terminal)
        return terminal.idle, terminal.user_draft_pending
    before = typed(host)
    assert submit("<task-notification>\n<status>completed</status>\n</task-notification>") == (False, True)
    assert typed(host) == before
    assert submit("") == (False, False)


def test_only_the_user_can_type_or_close(office):
    host, clock = office
    tick(host)
    assert wait_for(lambda: host.terminals.get(SECRETARY) is not None, host)
    with pytest.raises(PermissionError):
        host.terminals.write(ActorContext(kind="worker", actor_id="w"), SECRETARY, b"x")
    with pytest.raises(PermissionError):
        host.terminals.close(ActorContext(kind="main", actor_id="main"), SECRETARY)


def test_dispatch_opens_a_new_tab_with_the_handoff_and_its_turn_end_wakes_the_secretary(office):
    host, clock = office
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    ref = Inbox(host.store).receive_user_message("research this", USER)
    item = host.ledger.create_item({"title": "Research"}, USER, [ref])
    secretary = host.terminals.get(SECRETARY)
    context = RunContext(goal_id="__office__", run_id=secretary.run_id, actor_id="main", role="main",
                         grant_id="__office__", fence=1)
    result = asyncio.run(host.dispatcher.call(context, "create_execution", {
        "item_id": item["id"], "objective": "Compare winners", "expected_outcome": "A sourced brief", "requested_by": ref}))
    assert result["status"] == "ok", result
    execution_id = result["result"]["execution"]["execution_id"]
    assert host.terminals.get(execution_id) is not None
    asyncio.run(host.terminals.deliver_queued())
    assert wait_for(lambda: "echo:" in screen(host, execution_id) and "Compare winners" in screen(host, execution_id), host)
    assert wait_for(lambda: host.executions.get(execution_id)["last_sequence"] >= 1, host)
    with host.store.transaction() as connection:
        kinds = [row[0] for row in connection.execute("SELECT kind FROM inbox_events WHERE source='host'")]
    assert "execution.progress" in kinds
    assert {entry["key"] for entry in host.terminals.listing()} == {SECRETARY, execution_id}


def test_exited_secretary_terminal_is_reopened_on_the_same_session(office):
    host, clock = office
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    host.terminals.write(USER, SECRETARY, b"hi\r")
    assert wait_for(lambda: host.terminals.get(SECRETARY).session_id, host)
    session = host.terminals.get(SECRETARY).session_id
    host.terminals.close_now(SECRETARY)
    host.terminals.last_secretary_start = 0
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    argv = json.loads(screen(host).split("READY argv=")[-1].splitlines()[0])
    assert argv[argv.index("--resume") + 1] == session


def test_lost_enter_is_pressed_again_until_the_prompt_is_submitted(office):
    host, clock = office
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    host.terminals.submit_timeout = 0.3
    terminal = host.terminals.get(SECRETARY)
    original = host.terminals._press_enter
    swallowed = []

    def lose_first(t):
        if not swallowed:
            swallowed.append(True)  # the TUI was not ready: this Enter is lost
            return
        original(t)
    host.terminals._press_enter = lose_first
    asyncio.run(host.terminals.inject(SECRETARY, "long handoff text"))
    assert "echo:" not in screen(host)
    assert wait_for(lambda: "echo:" in screen(host) and "long handoff text" in screen(host), host)
    assert terminal.awaiting_submit is False


def test_status_reports_working_only_while_a_terminal_is_mid_turn(office):
    from fastapi.testclient import TestClient
    host, clock = office
    app = create_app(host, host.artifacts.paths, RuntimeSettings())
    app.state.model_execution_enabled = True
    app.state.auth.bind_origin("http://127.0.0.1:8765")
    client = TestClient(app, base_url="http://127.0.0.1:8765")
    headers = {"Authorization": "Bearer " + app.state.auth.ui_token}
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    assert client.get("/v1/status", headers=headers).json()["service"]["secretary"]["state"] == "resting"  # just opened
    host.terminals.write(USER, SECRETARY, b"hi\r")
    assert wait_for(lambda: host.terminals.get(SECRETARY).idle, host)
    assert client.get("/v1/status", headers=headers).json()["service"]["secretary"]["state"] == "resting"
    host.terminals.get(SECRETARY).idle = False  # a turn is in progress
    assert client.get("/v1/status", headers=headers).json()["service"]["secretary"]["state"] == "working"


def secretary_context(host):
    terminal = host.terminals.get(SECRETARY)
    return RunContext(goal_id="__office__", run_id=terminal.run_id, actor_id="main", role="main",
                      grant_id="__office__", fence=1)


def dispatch(host, item_id, objective):
    """The secretary hands work over that the user asked for (their message cited as requested_by)."""
    result = asyncio.run(host.dispatcher.call(secretary_context(host), "create_execution", {
        "item_id": item_id, "objective": objective, "expected_outcome": "A brief",
        "requested_by": Inbox(host.store).receive_user_message("去做吧", USER)}))
    assert result["status"] == "ok", result
    return result["result"]["execution"]["execution_id"]


def ready_item(host):
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    ref = Inbox(host.store).receive_user_message("research this", USER)
    return host.ledger.create_item({"title": "Research"}, USER, [ref])


def test_task_stop_closes_pty_and_user_continue_reuses_execution_with_new_fence(office):
    from fastapi.testclient import TestClient
    host, clock = office
    item = ready_item(host)
    ident = dispatch(host,item["id"],"Compare winners")
    asyncio.run(host.terminals.deliver_queued())
    assert wait_for(lambda: host.terminals.get(ident).session_id,host)
    app=create_app(host,host.artifacts.paths,RuntimeSettings());app.state.auth.bind_origin("http://127.0.0.1:8765")
    client=TestClient(app,base_url="http://127.0.0.1:8765")
    headers={"Authorization":"Bearer "+app.state.auth.ui_token,"Origin":"http://127.0.0.1:8765"}
    stopped=client.post(f"/v1/executions/{ident}/stop",headers=headers)
    assert stopped.status_code==200,stopped.text
    assert host.terminals.get(ident) is None
    assert host.executions.get(ident)["state"]=="stopped"
    with pytest.raises(PermissionError):
        asyncio.run(host._continue_execution(secretary_context(host),ident,"auto resume"))
    continued=client.post(f"/v1/executions/{ident}/continue",headers=headers)
    assert continued.status_code==200,continued.text
    assert host.terminals.get(ident).request.fence==2
    assert host.executions.get(ident)["state"]=="running"
    assert len(host.executions.list(item["id"]))==1


def test_one_execution_session_per_task(office):
    host, clock = office
    item = ready_item(host)
    first = dispatch(host, item["id"], "Compare winners")
    asyncio.run(host.terminals.deliver_queued())
    assert wait_for(lambda: host.terminals.get(first).idle, host)
    second = dispatch(host, item["id"], "Now look at judging criteria")
    assert second == first
    asyncio.run(host.terminals.deliver_queued())
    assert wait_for(lambda: "judging criteria" in screen(host, first), host)
    assert [t["key"] for t in host.terminals.listing()].count(first) == 1


def test_secretary_closes_and_user_reopens_the_same_session(office):
    host, clock = office
    item = ready_item(host)
    execution_id = dispatch(host, item["id"], "Compare winners")
    asyncio.run(host.terminals.deliver_queued())
    assert wait_for(lambda: host.terminals.get(execution_id).session_id, host)
    session = host.terminals.get(execution_id).session_id
    result = asyncio.run(host.dispatcher.call(secretary_context(host), "close_execution", {"execution_id": execution_id}))
    assert result["status"] == "ok", result
    assert wait_for(lambda: host.terminals.get(execution_id) is None, host)
    assert host.executions.get(execution_id)["locator"]["session_id"] == session
    asyncio.run(host.reopen_execution_terminal(USER, execution_id))
    assert wait_for(lambda: "READY" in screen(host, execution_id).split("echo:")[-1], host)
    argv = json.loads(screen(host, execution_id).split("READY argv=")[-1].splitlines()[0])
    assert argv[argv.index("--resume") + 1] == session


def test_secretary_cannot_close_an_executor_the_user_talked_to(office):
    host, clock = office
    item = ready_item(host)
    execution_id = dispatch(host, item["id"], "Compare winners")
    asyncio.run(host.terminals.deliver_queued())
    assert wait_for(lambda: host.terminals.get(execution_id).idle, host)
    host.terminals.write(USER, execution_id, b"what about judging?\r")
    assert wait_for(lambda: host.terminals.get(execution_id).idle, host)
    host.terminals.get(execution_id).last_user_input -= 600
    asyncio.run(host.dispatcher.call(secretary_context(host), "close_execution", {"execution_id": execution_id}))
    time.sleep(0.2)
    host.terminals.poll()
    assert host.terminals.get(execution_id) is not None  # the user's conversation is not cut off
    def idle_for_hours():
        # Keep it aged: on a slow Mac the echo of the user's line can arrive late and count as fresh activity.
        terminal = host.terminals.get(execution_id)
        if terminal is None:
            return True
        terminal.last_activity = time.time() - 3 * 3600
        return False
    assert wait_for(idle_for_hours, host)  # only long inactivity frees it


def test_only_secretary_run_executors_count_against_the_limit(office):
    host, clock = office
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    ref = Inbox(host.store).receive_user_message("three things", USER)
    items = [host.ledger.create_item({"title": f"Task {n}"}, USER, [ref]) for n in range(3)]
    first = dispatch(host, items[0]["id"], "One")
    dispatch(host, items[1]["id"], "Two")
    with pytest.raises(PermissionError, match="capacity"):  # two secretary-run executors fill the limit
        asyncio.run(host.dispatcher.call(secretary_context(host), "create_execution", {
            "item_id": items[2]["id"], "objective": "Three", "expected_outcome": "A brief", "requested_by": Inbox(host.store).receive_user_message("去做吧", USER)}))
    asyncio.run(host.terminals.deliver_queued())
    assert wait_for(lambda: host.terminals.get(first).idle, host)
    host.terminals.write(USER, first, b"I am taking this one\r")  # the user steps in
    host.terminals.poll()
    third = asyncio.run(host.dispatcher.call(secretary_context(host), "create_execution", {
        "item_id": items[2]["id"], "objective": "Three", "expected_outcome": "A brief", "requested_by": Inbox(host.store).receive_user_message("去做吧", USER)}))
    assert third["status"] == "ok", third


def test_close_waits_while_the_user_is_typing(office):
    host, clock = office
    item = ready_item(host)
    execution_id = dispatch(host, item["id"], "Compare winners")
    asyncio.run(host.terminals.deliver_queued())
    assert wait_for(lambda: host.terminals.get(execution_id).idle, host)
    host.terminals.write(USER, execution_id, b"half a thought")
    asyncio.run(host.dispatcher.call(secretary_context(host), "close_execution", {"execution_id": execution_id}))
    host.terminals.poll()
    assert host.terminals.get(execution_id) is not None
    host.terminals.get(execution_id).last_user_input -= 600
    assert host.terminals.get(execution_id) is not None  # time alone cannot erase an unsent draft
    host.terminals.write(USER,execution_id,b"\r")
    assert wait_for(lambda:not host.terminals.get(execution_id).user_draft_pending and host.terminals.get(execution_id).idle,host)
    # The user submitted a message, so reclaim follows the existing long-idle policy.
    host.terminals.get(execution_id).last_activity-=3*3600
    host.terminals.get(execution_id).last_user_input-=600
    assert wait_for(lambda: host.terminals.get(execution_id) is None, host)


def test_long_idle_executor_is_reclaimed(office):
    host, clock = office
    item = ready_item(host)
    execution_id = dispatch(host, item["id"], "Compare winners")
    asyncio.run(host.terminals.deliver_queued())
    assert wait_for(lambda: host.terminals.get(execution_id).idle, host)
    host.terminals.get(execution_id).last_activity -= 3 * 3600
    assert wait_for(lambda: host.terminals.get(execution_id) is None, host)
    assert host.terminals.get(SECRETARY) is not None  # the secretary is never reclaimed


def test_closing_a_slow_to_exit_terminal_does_not_freeze_the_host(office, tmp_path):
    """Claude can take seconds to exit (its exit hooks); closing must not wait for it, or every other request stalls."""
    host, clock = office
    item = ready_item(host)
    script = tmp_path / "slow-exit-claude"
    script.write_text("#!" + sys.executable + " -I\nimport signal\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n" + FAKE_CLAUDE)
    script.chmod(0o700)
    host.adapter.profile = host.adapter.profile.model_copy(update={"cli_path": script})   # the executor ignores SIGTERM
    host.terminals.exit_grace = 0.5
    ident = dispatch(host, item["id"], "Compare winners")
    asyncio.run(host.terminals.deliver_queued())
    assert wait_for(lambda: "READY" in screen(host, ident), host)
    process = host.terminals.terminals[ident].process
    started = time.monotonic()
    host.terminals.close(USER, ident)
    assert time.monotonic() - started < 0.3          # returns at once although the process ignores SIGTERM
    assert host.terminals.get(ident) is None         # already gone for the user and for Host deliveries
    assert process.poll() is None                    # still exiting in the background
    assert wait_for(lambda: process.poll() is not None and host.terminals.terminals[ident].process is None, host)
    with host.store.transaction() as connection:
        assert connection.execute("SELECT COUNT(*) FROM quota_reservations WHERE released_at IS NULL AND run_id!=?",
                                  (host.terminals.get(SECRETARY).run_id,)).fetchone()[0] == 0


def test_a_linked_session_is_resumed_with_the_reporting_tool_and_a_note(office, tmp_path):
    host, clock = office
    mcp = tmp_path / "mcp.json"
    mcp.write_text(json.dumps({"mcpServers": {"secretary_reporter": {"command": "true"}}}))
    host.terminals.open_user_session("linked", "Linked", "f101295b-16d3-49b0-87ba-5723114cbad1", str(tmp_path), reporting=mcp)
    assert wait_for(lambda: "READY" in screen(host, "linked"), host)
    argv = json.loads(screen(host, "linked").split("READY argv=")[-1].splitlines()[0])
    assert argv[argv.index("--mcp-config") + 1] == str(mcp)
    assert "report_progress" in argv[argv.index("--append-system-prompt") + 1]
    host.terminals.close_now("linked")


def test_an_enter_that_starts_no_turn_or_an_interrupted_turn_does_not_leave_the_session_busy(office):
    """Enter on an empty line or a /command, and Esc mid-turn, send no Stop hook: the session must not stay busy."""
    host, clock = office
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    terminal = host.terminals.get(SECRETARY)
    terminal.idle = True                                   # sitting at its prompt
    host.terminals.write(USER, SECRETARY, b"\r")
    assert terminal.idle                                   # Enter alone is not a turn; the submit hook decides
    terminal.idle = False                                  # a turn is running…
    host.terminals._observe(terminal, "  ⎿  Interrupted · What should Claude do instead?\r\n".encode())
    assert terminal.idle                                   # …and Esc ended it


def test_a_turn_that_fails_on_an_api_error_ends_the_turn_and_pauses_host_messages(office):
    """Claude sends StopFailure, not Stop, when the model service fails; the session must not look busy forever."""
    host, clock = office
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    terminal = host.terminals.get(SECRETARY)
    terminal.prompted, terminal.idle = True, False          # a turn is running…
    with open(terminal.hook_file, "a", encoding="utf-8") as log:
        log.write(json.dumps({"hook_event_name": "StopFailure", "session_id": terminal.session_id}) + "\n")
    host.terminals.poll()
    assert terminal.idle                                    # …and the API error ended it
    assert not host.terminals.can_inject(SECRETARY)         # Host messages wait a moment before trying again
    terminal.retry_after = 0
    assert host.terminals.can_inject(SECRETARY)
    settings = json.loads(Path(screen(host).split('"--settings", "')[1].split('"')[0]).read_text())
    assert "StopFailure" in settings["hooks"]


def test_claude_sessions_attention_starts_never_update_themselves(office):
    """Updating the CLI is the user's call; a background update could also stall or change a running session."""
    host, clock = office
    tick(host)
    assert wait_for(lambda: "AUTOUPDATER=" in screen(host), host)
    assert "AUTOUPDATER=1" in screen(host)


def test_broken_claude_counts_as_unavailable_for_a_task(office, tmp_path):
    """The command is still on PATH but no longer runs: "去推进" says so and offers the other tool, as if uninstalled."""
    from attention.agents import tool_health
    from attention.goals.secretary import ToolUnavailable
    host, clock = office
    item = ready_item(host)
    first = dispatch(host, item["id"], "Compare winners")
    asyncio.run(host.terminals.deliver_queued())
    assert wait_for(lambda: host.terminals.get(first).idle, host)
    assert host.tools_available()["claude"]
    asyncio.run(host.dispatcher.call(secretary_context(host), "close_execution", {"execution_id": first}))
    assert wait_for(lambda: host.terminals.get(first) is None, host)
    broken = tmp_path / "broken-claude"
    broken.write_text("#!" + sys.executable + " -I\nimport sys; sys.stderr.write('Error: Cannot find module'); sys.exit(1)\n")
    broken.chmod(0o700)
    host.adapter.profile = host.adapter.profile.model_copy(update={"cli_path": broken})
    tool_health.forget()
    assert host.tools_available()["claude"] is False
    with pytest.raises(ToolUnavailable, match="用不了"):
        asyncio.run(host.open_task_session(USER, item["id"]))


def test_a_turn_whose_hook_never_reported_ends_from_claudes_own_record(office, tmp_path):
    """Once a Stop hook hung for over ten minutes and the secretary looked busy for ever. Claude's record says the
    turn is over (a final answer, then quiet): end it, and ignore the hook's late report of that same turn."""
    host, clock = office
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    terminal = host.terminals.get(SECRETARY)
    terminal.idle, terminal.prompted, terminal.session_id = False, True, "s-stuck"
    transcript = tmp_path / "record" / "s-stuck.jsonl"
    transcript.parent.mkdir()
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - 200))
    transcript.write_text(json.dumps({"type": "assistant", "timestamp": stamp, "message": {"stop_reason": "end_turn"}}) + "\n")
    terminal.transcript = transcript
    terminal.last_hook_at = time.time() - 10      # its hook spoke recently: wait
    host.terminals.poll()
    assert terminal.idle is False
    terminal.last_hook_at = time.time() - 200     # quiet long enough after the final answer
    host.terminals.poll()
    assert terminal.idle is True
    turns = terminal.turns
    with open(terminal.hook_file, "a") as stream:  # the hung hook finally reports the same turn
        stream.write(json.dumps({"hook_event_name": "Stop", "session_id": "s-stuck"}) + "\n")
    terminal.idle = False                          # (as if something else were going on)
    host.terminals._read_hooks(terminal)
    assert terminal.turns == turns and terminal.idle is False   # not counted as a second turn ending


# What xterm.js in the window answers by itself when a fresh Claude starts (seen in Dev while switching tools).
TERMINAL_REPLIES = (b'\x1b[I\x1b[8;0$y\x1b[?1007;0$y\x1b[?1;2c\x1b[1;1R', b'\x1b[O\x1b[?1;2c', b'\x1b[O', b'\x1b[I',
                    b'\x1b]11;rgb:1e1e/1f1f/1c1c\x1b\\', b'\x1bP>|xterm.js(5.5.0)\x1b\\')


def test_the_window_terminals_own_replies_are_not_the_user_typing(office):
    # Each reply used to count as typing and hold Host messages for the typing grace: after a tool switch the
    # handoff waited about 30 seconds while the window's terminal kept answering Claude and reporting focus.
    host,clock=office
    host.terminals.typing_grace=5.0
    tick(host)
    assert wait_for(lambda:'READY' in screen(host) and host.terminals.can_inject(SECRETARY),host)
    terminal=host.terminals.get(SECRETARY)
    before=terminal.last_user_input
    for reply in TERMINAL_REPLIES:
        host.terminals.write(USER,SECRETARY,reply)
        assert host.terminals.can_inject(SECRETARY), reply
    assert terminal.last_user_input==before and not terminal.user_draft_pending


def test_a_focus_report_does_not_cancel_a_host_message_being_submitted(office):
    host,clock=office;tick(host)
    assert wait_for(lambda:'READY' in screen(host) and host.terminals.can_inject(SECRETARY),host)
    terminal=host.terminals.get(SECRETARY)
    terminal.host_delivery_id,terminal.awaiting_submit="delivery-1",True   # a Host message is on its way in
    host.terminals.write(USER,SECRETARY,b'\x1b[O')
    assert terminal.host_delivery_id=="delivery-1" and terminal.awaiting_submit


def test_only_spaces_are_not_an_unsent_draft(office):
    host,clock=office;tick(host)
    assert wait_for(lambda:'READY' in screen(host),host)
    terminal=host.terminals.get(SECRETARY)
    row=lambda:next(t for t in host.terminals.listing() if t["key"]==SECRETARY)
    for spaces in (b'   ','　　'.encode(),b'\t '):
        host.terminals.write(USER,SECRETARY,spaces)
        assert not terminal.user_draft_pending and row()["user_typing"] is False, spaces
    host.terminals.write(USER,SECRETARY,b'\x15')   # clear the line again


def test_scrolling_or_clicking_in_the_terminal_is_not_typing(office):
    host,clock=office
    host.terminals.typing_grace=5.0
    tick(host)
    assert wait_for(lambda:'READY' in screen(host) and host.terminals.can_inject(SECRETARY),host)
    terminal=host.terminals.get(SECRETARY)
    before=terminal.last_user_input
    for report in (b'\x1b[<64;10;5M',b'\x1b[<65;10;5M\x1b[<65;10;5M',b'\x1b[<0;10;5M\x1b[<0;10;5m',b'\x1b[<35;3;3M'):
        host.terminals.write(USER,SECRETARY,report)
        assert host.terminals.can_inject(SECRETARY), report
    assert terminal.last_user_input==before and not terminal.user_draft_pending


def test_a_stream_wakes_as_soon_as_the_terminal_writes(office):
    host,clock=office;tick(host)
    assert wait_for(lambda:'READY' in screen(host) and host.terminals.can_inject(SECRETARY),host)
    async def go():
        cursor=host.terminals.read(SECRETARY,0)["offset"]
        waiting=asyncio.create_task(host.terminals.wait_output(SECRETARY,cursor,timeout=5))
        await asyncio.sleep(0.2)
        started=time.monotonic()
        host.terminals.write(USER,SECRETARY,b"ping\r")      # the fake echoes it
        await waiting
        return time.monotonic()-started
    took=asyncio.run(go())
    assert took<1.0, took


def ready_secretary(host):
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    terminal = host.terminals.get(SECRETARY)
    terminal.idle, terminal.prompted, terminal.last_user_input = True, True, 0
    return terminal


def events_of_kind(host, kind):
    with host.store.transaction() as connection:
        return [(row[0], json.loads(row[1])) for row in connection.execute(
            "SELECT state,payload_json FROM inbox_events WHERE kind=? ORDER BY rowid", (kind,))]


def test_a_message_whose_turn_fails_is_handed_back_to_the_secretary_not_dropped(office):
    """A turn that ends on a model-service error did not handle what it was given. The message isn't crossed off: the
    secretary gets it again once the service works, told to check what it already did so nothing is done twice."""
    host, clock = office
    terminal = ready_secretary(host)
    Inbox(host.store).receive_user_message("FAILTURN 明天提醒我交房租", USER)
    tick(host)
    assert wait_for(lambda: terminal.idle and terminal.delivery_id is None, host)
    assert terminal.failures == 1 and not host.terminals.can_inject(SECRETARY)   # wait before trying again
    notices = events_of_kind(host, "delivery.unconfirmed")
    assert len(notices) == 1 and notices[0][0] == "pending"
    assert "交房租" in notices[0][1]["events"][0]["text"]
    terminal.retry_after = 0
    tick(host)
    assert wait_for(lambda: "核对上次没确认的消息" in screen(host), host)
    assert wait_for(lambda: events_of_kind(host, "delivery.unconfirmed")[0][0] == "processed", host)
    assert terminal.failures == 0   # a turn that ended normally


def test_a_routine_check_whose_turn_fails_is_simply_dropped(office):
    host, clock = office
    terminal = ready_secretary(host)
    from attention.goals.secretary import PERIODIC_PURPOSE
    from attention.contracts import RuntimeEvent
    host.store.ingest(RuntimeEvent(event_id="check-1", source="timer", source_key="check-1", kind="timer.due",
                                   goal_id="__office__", payload={"purpose": PERIODIC_PURPOSE}, created_at=clock.now()),
                      ActorContext(kind="host", actor_id="scheduler"))
    original = host.terminals.inject
    async def failing(key, text, ids=(), note=None):
        await original(key, "FAILTURN " + text, ids, note=note)
    host.terminals.inject = failing
    tick(host)
    assert wait_for(lambda: terminal.idle and terminal.delivery_id is None and terminal.failures == 1, host)
    assert events_of_kind(host, "delivery.unconfirmed") == []
    assert events_of_kind(host, "timer.due")[0][0] == "processed"


def test_a_notice_whose_turn_fails_again_keeps_the_original_messages(office):
    host, clock = office
    terminal = ready_secretary(host)
    Inbox(host.store).receive_user_message("FAILTURN 明天提醒我交房租", USER)
    tick(host)
    assert wait_for(lambda: terminal.delivery_id is None and terminal.failures == 1, host)
    original = host.terminals.inject
    async def failing(key, text, ids=(), note=None):
        await original(key, "FAILTURN " + text, ids, note=note)
    host.terminals.inject = failing
    terminal.retry_after = 0
    tick(host)
    assert wait_for(lambda: terminal.delivery_id is None and terminal.failures == 2, host)
    notices = events_of_kind(host, "delivery.unconfirmed")
    assert [state for state, _ in notices] == ["processed", "pending"]
    assert "交房租" in notices[1][1]["events"][0]["text"]
    assert terminal.retry_after - time.time() > host.terminals.failure_pause * 1.5   # waits longer each time


def test_a_codex_turn_that_fails_on_screen_hands_its_message_back_too(office):
    host, clock = office
    terminal = ready_secretary(host)
    terminal.tool = "codex"
    terminal.codex_hooks = True
    Inbox(host.store).receive_user_message("CODEXFAIL 明天提醒我交房租", USER)
    tick(host)
    assert wait_for(lambda: terminal.idle and terminal.delivery_id is None and terminal.failures == 1, host)
    notices = events_of_kind(host, "delivery.unconfirmed")
    assert len(notices) == 1 and "交房租" in notices[0][1]["events"][0]["text"]


def test_every_host_event_the_secretary_has_words_for_reaches_it(office):
    """A Host event the secretary is meant to read was once dropped as bookkeeping: its notice never arrived."""
    host, clock = office
    from attention.contracts import RuntimeEvent
    from attention.goals.secretary import SECRETARY_HOST_EVENTS
    import attention.goals.secretary as secretary_module, inspect
    worded = set(re.findall(r'event\.kind == "([a-z._]+)"', inspect.getsource(secretary_module._event_text)))
    host_worded = worded - {"user.message", "user.feedback", "secretary.handoff"}
    assert host_worded <= SECRETARY_HOST_EVENTS
    delivered = []
    async def capture(events):
        delivered.extend(event.kind for event in events)
        return {"started": []}
    host._deliver_to_terminal = capture
    for index, kind in enumerate(sorted(SECRETARY_HOST_EVENTS)):
        host.store.ingest(RuntimeEvent(event_id=f"host-{index}", source="host", source_key=f"host-{index}", kind=kind,
                                       goal_id="__office__", payload={"events": [], "item_id": "x", "title": "t", "what": "withdrawn"},
                                       created_at=clock.now()), ActorContext(kind="host", actor_id="test"))
    asyncio.run(host._advance(host.store.pending()))
    assert set(delivered) == SECRETARY_HOST_EVENTS


def test_a_codex_turn_whose_end_never_arrives_ends_once_its_screen_is_quiet(office):
    """Codex reports a turn's end through `notify`; if that never comes, its screen (which counts the seconds while it
    works) going quiet for a while means it is back at its prompt, so the session doesn't look busy forever."""
    host, clock = office
    terminal = ready_secretary(host)
    host.terminals._drain = lambda terminal: None          # the stand-in's start-up text can come late on a slow Mac
    terminal.tool, terminal.idle = "codex", False
    terminal.last_hook_at = terminal.last_activity = time.time() - 30
    host.terminals.poll()
    assert not terminal.idle                               # still counting: working
    terminal.last_hook_at = terminal.last_activity = time.time() - 91
    host.terminals.poll()
    assert terminal.idle
