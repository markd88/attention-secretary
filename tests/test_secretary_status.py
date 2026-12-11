"""The secretary's badge: working, resting, or something that needs the user.

"Hasn't been able to reply" looks only at the outcome: something for the secretary not yet handled, timed while the
secretary is idle (not mid-turn, no unsent draft of the user's), awake time only; 15 minutes of that, and the badge
says so, whatever the cause (failed turns, sign-in screen, no network, a message that never got in).

Scenario table agreed with the user (2026-12-10), row → test:
 idle → resting, replying → working: test_resting_when_idle_and_working_while_any_terminal_is_mid_turn
 an executor working → working: test_an_executor_at_work_counts_as_working
 a failure that clears up within minutes → nothing: test_a_failure_that_clears_up_within_minutes_never_shows
 sign-in expired / quota (turns keep failing) → not_replying in 15 min: test_turns_that_keep_failing_show_after_fifteen_minutes
 held at the sign-in screen → not_replying in 15 min: test_held_at_the_sign_in_screen_shows_after_fifteen_minutes
 no network for long with work waiting → not_replying: test_no_network_for_long_with_work_waiting_shows
 no network, nothing to do → resting: test_no_network_with_nothing_to_do_shows_nothing
 a long task (mid-turn) → working, the clock paused: test_a_long_turn_pauses_the_clock
 the user's unsent draft → the clock paused: test_the_users_draft_pauses_the_clock
 only routine checks, each failing → not_replying: test_routine_checks_that_keep_failing_show_too
 a routine check failing once, then fine → nothing: test_a_routine_check_failing_once_is_tried_again_and_clears
 a draft left alone 15+ minutes no longer pauses the clock: test_a_draft_left_alone_long_stops_pausing_the_clock
 an input blocked behind a pending decision isn't owed: test_inputs_waiting_on_a_user_decision_are_not_owed
 what an error says never decides it: test_what_a_failure_says_never_decides_it
 a night asleep doesn't count: test_time_asleep_never_counts
 tool missing/old → not_started: test_a_tool_that_cannot_start_needs_the_user
 no tool chosen → not_started: test_no_tool_chosen_or_work_disabled_is_not_started
 restarted within seconds → unchanged; missing 90 s → not_started: test_a_missing_secretary_terminal…
 quits right after starting twice → not_started: test_quitting_twice_right_after_starting_needs_the_user
 quitting/updating → resting: test_quitting_or_updating_shows_resting
 a question menu / permission prompt waiting (real test 2026-12-10) → waiting_on_you until answered:
   test_a_question_waiting_for_the_user_shows_yellow_until_they_answer, test_a_question_clears_when_the_turn_ends,
   test_other_notifications_say_nothing, test_an_executor_waiting_for_the_user_is_not_working
 the window losing the Host: tests/js/reconnect_badge_harness.js (test_web_rendering)
"""
import asyncio
import json
import time
from datetime import timedelta

from attention.agents.terminals import SECRETARY
from attention.runtime import secretary_status
from attention.runtime.inbox import Inbox
from test_secretary_terminal import office, tick, wait_for, screen, USER, ready_secretary  # noqa: F401  (fixture)


class Awake:
    """Awake time under test control (real awake time stops while the Mac sleeps)."""
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def shown(host):
    return secretary_status.compute(host, True)


def awake_clock(host):
    clock = Awake()
    host.monotonic = clock
    return clock

def test_resting_when_idle_and_working_while_any_terminal_is_mid_turn(office):
    host, clock = office
    terminal = ready_secretary(host)
    assert shown(host) == {"state": "resting", "reason": None, "target": None}
    terminal.idle = False
    assert shown(host)["state"] == "working"



def test_a_tool_that_cannot_start_needs_the_user(office):
    host, clock = office
    ready_secretary(host)
    host.setup = {"ok": False, "checks": [], "summary": "没找到 Claude Code"}
    assert shown(host) == {"state": "attention", "reason": "not_started", "target": "setup"}
    host.setup = {"ok": True, "checks": []}
    assert shown(host)["state"] == "resting"



def test_no_tool_chosen_or_work_disabled_is_not_started(office):
    host, clock = office
    ready_secretary(host)
    assert secretary_status.compute(host, False) == {"state": "attention", "reason": "not_started", "target": "settings"}



def test_quitting_twice_right_after_starting_needs_the_user(office):
    host, clock = office
    ready_secretary(host)
    host._quick_exits = 1
    assert shown(host)["state"] == "resting"
    host._quick_exits = 2
    assert shown(host) == {"state": "attention", "reason": "not_started", "target": "secretary"}



def test_a_missing_secretary_terminal_needs_the_user_only_after_a_while_awake(office):
    """It can't open, or it went away and hasn't come back. A normal restart takes seconds, so that isn't shown."""
    host, clock = office
    awake = awake_clock(host)
    ready_secretary(host)
    host.terminals.close_now(SECRETARY)
    host.terminals.last_secretary_start = time.time()      # it was just (re)started: don't reopen yet
    asyncio.run(host.tick())
    assert host.secretary_missing_since == awake.now
    awake.now += 60
    assert shown(host)["state"] == "resting"
    awake.now += 31
    assert shown(host) == {"state": "attention", "reason": "not_started", "target": "secretary"}
    host.terminals.last_secretary_start = 0                # Attention reopens it
    asyncio.run(host.tick())
    assert wait_for(lambda: host.terminals.get(SECRETARY) is not None, host)
    asyncio.run(host.tick())
    assert host.secretary_missing_since is None and shown(host)["state"] != "attention"



def test_status_reports_the_badge_and_changes_are_logged(office):
    from pathlib import Path
    from fastapi.testclient import TestClient
    from attention.api.routes import create_app
    from attention.contracts import RuntimeSettings
    host, clock = office
    app = create_app(host, host.artifacts.paths, RuntimeSettings())
    app.state.model_execution_enabled = True
    app.state.auth.bind_origin("http://127.0.0.1:8765")
    client = TestClient(app, base_url="http://127.0.0.1:8765")
    headers = {"Authorization": "Bearer " + app.state.auth.ui_token}
    ready_secretary(host)
    service = client.get("/v1/status", headers=headers).json()["service"]
    assert service["secretary"] == {"state": "resting", "reason": None, "target": None} and "trouble" not in service
    host.setup = {"ok": False, "checks": []}
    assert client.get("/v1/status", headers=headers).json()["service"]["secretary"]["reason"] == "not_started"
    secretary_status.track(host, True)
    lines = [json.loads(line) for line in open(Path(host.events.folder) / "events.log", encoding="utf-8")]
    assert any(line["event"] == "secretary_status" and line["reason"] == "not_started" for line in lines)



def test_an_executor_at_work_counts_as_working(office, monkeypatch):
    host, clock = office
    ready_secretary(host)
    listing = host.terminals.listing
    monkeypatch.setattr(host.terminals, "listing", lambda: listing() + [{"key": "execution-1", "open": True, "idle": False}])
    assert shown(host)["state"] == "working"



def test_quitting_or_updating_shows_resting(office):
    from attention.lifecycle import KEY
    host, clock = office
    ready_secretary(host)
    host.setup = {"ok": False, "checks": []}
    with host.store.transaction() as connection:
        connection.execute("INSERT INTO settings(key,value_json) VALUES (?,?)", (KEY, json.dumps({"stopped": True, "confirmed": True})))
    assert shown(host) == {"state": "resting", "reason": None, "target": None}


def run_step(host, probe):
    from attention.api.routes import create_app
    from attention.contracts import RuntimeSettings
    from attention.daemon import step
    app = create_app(host, host.artifacts.paths, RuntimeSettings())
    app.state.model_execution_enabled = True
    host.availability.probe = probe
    asyncio.run(step(host, app))



def step(host, network=True):
    """One Host loop step, as the daemon runs it every second."""
    run_step(host, lambda target: network)
    host.availability.next_probe = None


def later(host, awake, minutes, network=True):
    """Let `minutes` of awake time pass, the Host looping meanwhile (a step at the end is enough for the clock)."""
    awake.now += minutes * 60
    step(host, network)


def always_failing(host):
    original = host.terminals.inject
    async def failing(key, text, ids=(), note=None):
        await original(key, "FAILTURN " + text, ids, note=note)
    host.terminals.inject = failing
    return original


def fail_once_more(host, terminal):
    """The Host steps every second: the next attempt goes in, fails within seconds, and a step sees it idle again
    (held off retrying until the test moves time on)."""
    terminal.retry_after = 0
    step(host)
    assert wait_for(lambda: terminal.idle and terminal.delivery_id is None, host)
    terminal.retry_after = time.time() + 3600
    step(host)


NOT_REPLYING = {"state": "attention", "reason": "not_replying", "target": "secretary"}


def test_a_failure_that_clears_up_within_minutes_never_shows(office):
    host, clock = office
    awake = awake_clock(host)
    terminal = ready_secretary(host)
    step(host)
    Inbox(host.store).receive_user_message("FAILTURN 明天提醒我交房租", USER)
    step(host)
    assert wait_for(lambda: terminal.failures == 1, host)
    later(host, awake, 5)
    assert shown(host)["state"] == "resting"
    terminal.retry_after = 0
    step(host)                                             # the notice goes in and is handled normally
    assert wait_for(lambda: terminal.failures == 0 and terminal.idle, host)
    later(host, awake, 20)
    assert shown(host)["state"] == "resting" and host.owed_secs == 0


def test_turns_that_keep_failing_show_after_fifteen_minutes(office):
    host, clock = office
    awake = awake_clock(host)
    terminal = ready_secretary(host)
    step(host)
    original = always_failing(host)
    Inbox(host.store).receive_user_message("明天提醒我交房租", USER)
    for _ in range(4):                                     # keeps failing, retried every few minutes
        fail_once_more(host, terminal)
        later(host, awake, 3.5)
    assert shown(host)["state"] == "resting"               # 14 minutes stuck
    later(host, awake, 1.5)
    assert shown(host) == NOT_REPLYING
    host.terminals.inject = original                       # e.g. signed in again
    terminal.retry_after = 0
    step(host)
    assert wait_for(lambda: terminal.failures == 0 and terminal.idle, host)
    step(host)
    assert shown(host)["state"] == "resting"


def test_held_at_the_sign_in_screen_shows_after_fifteen_minutes(office):
    host, clock = office
    awake = awake_clock(host)
    terminal = ready_secretary(host)
    terminal.awaiting_login = True
    step(host)
    Inbox(host.store).receive_user_message("明天提醒我交房租", USER)
    step(host)
    later(host, awake, 14)
    assert shown(host)["state"] == "resting"
    later(host, awake, 2)
    assert shown(host) == NOT_REPLYING
    terminal.awaiting_login = False
    step(host)
    assert wait_for(lambda: "交房租" in screen(host) and terminal.idle, host)
    step(host)
    assert shown(host)["state"] == "resting"


def test_no_network_for_long_with_work_waiting_shows(office):
    host, clock = office
    awake = awake_clock(host)
    ready_secretary(host)
    step(host, network=False)
    Inbox(host.store).receive_user_message("明天提醒我交房租", USER)
    step(host, network=False)
    later(host, awake, 10, network=False)
    assert shown(host)["state"] == "resting"
    later(host, awake, 6, network=False)
    assert shown(host) == NOT_REPLYING


def test_no_network_with_nothing_to_do_shows_nothing(office):
    host, clock = office
    awake = awake_clock(host)
    ready_secretary(host)
    for _ in range(3):
        later(host, awake, 10, network=False)
    assert shown(host)["state"] == "resting"


def test_a_long_turn_pauses_the_clock(office):
    """A long task, or a reply the Mac slept through: the secretary is working, so nothing waiting on it is stuck."""
    host, clock = office
    awake = awake_clock(host)
    terminal = ready_secretary(host)
    terminal.idle = False                                  # mid-turn
    step(host)
    Inbox(host.store).receive_user_message("明天提醒我交房租", USER)
    for _ in range(6):
        later(host, awake, 10)
    assert shown(host)["state"] == "working" and host.owed_secs < 60


def test_the_users_draft_pauses_the_clock(office):
    host, clock = office
    awake = awake_clock(host)
    terminal = ready_secretary(host)
    terminal.user_draft_pending, terminal.draft = True, "明天记得"   # typed in the secretary's terminal, not sent
    terminal.last_user_input = time.time()
    step(host)
    Inbox(host.store).receive_user_message("明天提醒我交房租", USER)
    for _ in range(6):
        later(host, awake, 10)
    assert shown(host)["state"] == "resting"


def test_routine_checks_that_keep_failing_show_too(office):
    """A failed routine check isn't sent again, but the secretary still didn't manage it: that counts."""
    host, clock = office
    awake = awake_clock(host)
    terminal = ready_secretary(host)
    always_failing(host)
    from attention.goals.secretary import PERIODIC_PURPOSE
    from attention.contracts import ActorContext, RuntimeEvent
    for index in range(4):
        host.store.ingest(RuntimeEvent(event_id=f"check-{index}", source="timer", source_key=f"check-{index}", kind="timer.due",
                                       goal_id="__office__", payload={"purpose": PERIODIC_PURPOSE}, created_at=clock.now()),
                          ActorContext(kind="host", actor_id="scheduler"))
        fail_once_more(host, terminal)
        later(host, awake, 4)
    assert shown(host) == NOT_REPLYING


def test_what_a_failure_says_never_decides_it(office):
    """Error text (or the conversation on screen) used to be searched for words like "expired" or "payment"."""
    host, clock = office
    terminal = ready_secretary(host)
    step(host)
    Inbox(host.store).receive_user_message("FAILTURN OPT 下个月 expired，记得交 payment，401", USER)
    step(host)
    assert wait_for(lambda: terminal.failures == 1, host)
    step(host)
    assert shown(host)["state"] == "resting"


def test_time_asleep_never_counts(office):
    """Awake time stops while the Mac sleeps; the wall clock running ahead a whole night changes nothing."""
    host, clock = office
    awake = awake_clock(host)
    terminal = ready_secretary(host)
    terminal.awaiting_login = True
    step(host)
    Inbox(host.store).receive_user_message("明天提醒我交房租", USER)
    step(host)
    clock.offset += timedelta(hours=9)                      # a night asleep: no awake time passed
    step(host)
    assert shown(host)["state"] == "resting"


def routine_check(host, clock, ident):
    from attention.goals.secretary import PERIODIC_PURPOSE
    from attention.contracts import ActorContext, RuntimeEvent
    host.store.ingest(RuntimeEvent(event_id=ident, source="timer", source_key=ident, kind="timer.due", goal_id="__office__",
                                   payload={"purpose": PERIODIC_PURPOSE}, created_at=clock.now()),
                      ActorContext(kind="host", actor_id="scheduler"))


def test_a_routine_check_failing_once_is_tried_again_and_clears(office):
    """A failed routine check isn't replayed, but one fresh check goes in once the retry pause is over: a service that
    recovered clears the badge's clock in about a minute instead of leaving it to run until the next scheduled check."""
    host, clock = office
    awake = awake_clock(host)
    terminal = ready_secretary(host)
    original = always_failing(host)
    routine_check(host, clock, "check-1")
    fail_once_more(host, terminal)
    assert host.secretary_owes()
    host.terminals.inject = original                         # the service is fine again
    terminal.retry_after = 0
    step(host)
    assert wait_for(lambda: terminal.idle and terminal.delivery_id is None and terminal.failures == 0, host)
    later(host, awake, 20)
    assert shown(host)["state"] == "resting" and host.owed_secs == 0


def test_a_draft_left_alone_long_stops_pausing_the_clock(office):
    """The draft still keeps Host messages out of the box, but after 15 minutes untouched the badge stops waiting on it:
    a draft the Host wrongly thinks is there would otherwise hide a stuck secretary for good."""
    host, clock = office
    awake = awake_clock(host)
    terminal = ready_secretary(host)
    terminal.user_draft_pending, terminal.draft = True, "明天记得"
    terminal.last_user_input = time.time() - 16 * 60
    step(host)
    Inbox(host.store).receive_user_message("明天提醒我交房租", USER)
    step(host)
    later(host, awake, 16)
    assert shown(host) == NOT_REPLYING
    assert "交房租" not in screen(host)                         # never typed into the draft


def test_inputs_waiting_on_a_user_decision_are_not_owed(office):
    host, clock = office
    ready_secretary(host)
    event = Inbox(host.store).receive_user_message("明天提醒我交房租", USER)
    event_id = event["event_id"] if isinstance(event, dict) else getattr(event, "event_id", event)
    with host.store.transaction() as connection:
        connection.execute("INSERT INTO decisions(decision_id,goal_id,question,state,proposal_json,payload_hash,created_at)"
                           " VALUES (?,?,?,?,?,?,?)",
                           ("d1", "__office__", "?", "pending", json.dumps({"kind": "run_failure", "input_event_ids": [event_id]}),
                            "h", clock.now().isoformat()))
    assert not host.secretary_owes()


WAITING = {"state": "attention", "reason": "waiting_on_you", "target": "secretary"}


def notify(host, terminal, kind, session_id=None):
    with open(terminal.hook_file, "a") as stream:
        stream.write(json.dumps({"hook_event_name": "Notification", "notification_type": kind,
                                 "message": "Claude needs your permission",
                                 "session_id": session_id or terminal.session_id}) + "\n")
    host.terminals._read_hooks(terminal)


def test_a_question_waiting_for_the_user_shows_yellow_until_they_answer(office):
    """Real test 2026-12-10: a question menu (AskUserQuestion) or a permission prompt kept the badge on working for
    good. Claude says so with its Notification hook; the badge then asks the user, and goes back once they answer."""
    host, clock = office
    terminal = ready_secretary(host)
    terminal.idle = False
    notify(host, terminal, "permission_prompt")
    assert shown(host) == WAITING
    host.terminals.write(USER, SECRETARY, b"\x1b[I")           # the window reporting focus is not an answer
    host.terminals.write(USER, SECRETARY, b"\x1b[<64;10;5M")   # nor is scrolling
    assert shown(host) == WAITING
    host.terminals.write(USER, SECRETARY, b"\r")               # the user picks an option
    assert shown(host)["state"] == "working"


def test_a_question_clears_when_the_turn_ends(office):
    host, clock = office
    terminal = ready_secretary(host)
    terminal.idle = False
    notify(host, terminal, "elicitation_dialog")
    assert shown(host) == WAITING
    with open(terminal.hook_file, "a") as stream:
        stream.write(json.dumps({"hook_event_name": "Stop", "session_id": terminal.session_id}) + "\n")
    host.terminals._read_hooks(terminal)
    assert shown(host)["state"] == "resting"


def test_other_notifications_say_nothing(office):
    """idle_prompt fires a minute after a turn ended (Claude waiting for the next message): nothing is wrong."""
    host, clock = office
    terminal = ready_secretary(host)
    notify(host, terminal, "idle_prompt")
    notify(host, terminal, "auth_success")
    assert shown(host)["state"] == "resting"
    terminal.idle, terminal.session_id = False, "this-session"
    notify(host, terminal, "permission_prompt", session_id="another-session")   # an old session's late report
    assert shown(host)["state"] == "working"


def test_an_executor_waiting_for_the_user_is_not_working(office, monkeypatch):
    """A task session waiting on the user isn't working; it isn't the secretary's problem either."""
    host, clock = office
    ready_secretary(host)
    listing = host.terminals.listing
    monkeypatch.setattr(host.terminals, "listing", lambda: listing() + [
        {"key": "execution-1", "open": True, "idle": False, "waiting_on_user": True}])
    assert shown(host) == {"state": "resting", "reason": None, "target": None}
