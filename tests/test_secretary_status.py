"""The secretary's badge: working, resting, or one of two things Attention sees itself that need the user.

The scenario table agreed with the user (2026-12-10), row → test:
 1 idle → resting, 2 replying → working: test_resting_when_idle_and_working_while_any_terminal_is_mid_turn
 3 an executor working → working: test_an_executor_at_work_counts_as_working
 4/11 mid-turn however long → working, never yellow: test_waiting_while_the_secretary_is_mid_turn_does_not_count
 5 network down, idle → resting: test_the_network_down_shows_nothing
 6 failures while the network is down → resting: test_failures_while_the_network_is_down_are_the_networks_not_the_secretarys
 7 two failures with the network up → not_replying: test_failures_while_the_network_works_count (+ two_failed_turns…)
 8 one failure → resting: test_two_failed_turns_in_a_row…, test_what_a_failure_says_never_decides_it
 9 sign-in screen 10 min → not_replying: test_something_waiting_ten_awake_minutes…; trust: test_a_folder_trust_question…
10 the user's draft → unaffected: test_a_draft_or_typing_holding_messages_back_is_not_the_secretary_failing
12 tool missing/old → not_started: test_a_tool_that_cannot_start_needs_the_user
13 no tool chosen → not_started: test_no_tool_chosen_or_work_disabled_is_not_started
14 restarted within seconds → unchanged, 16 missing 90 s → not_started: test_a_missing_secretary_terminal…
15 quits right after starting twice → not_started: test_quitting_twice_right_after_starting_needs_the_user
17 a night asleep doesn't count: test_time_asleep_never_counts
18 quitting/updating → resting: test_quitting_or_updating_shows_resting
19/20 the window losing the Host: tests/js/reconnect_badge_harness.js (test_web_rendering)
"""
import asyncio
import json
import time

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


def test_two_failed_turns_in_a_row_mean_the_secretary_is_not_replying_until_one_ends_normally(office):
    host, clock = office
    terminal = ready_secretary(host)
    Inbox(host.store).receive_user_message("FAILTURN 第一条", USER)
    tick(host)
    assert wait_for(lambda: terminal.failures == 1, host)
    run_step(host, lambda target: True)
    assert shown(host)["state"] == "resting"              # one failure is common: a blip, a busy service
    original = host.terminals.inject
    async def failing(key, text, ids=(), note=None):
        await original(key, "FAILTURN " + text, ids, note=note)
    host.terminals.inject = failing
    terminal.retry_after = 0
    tick(host)
    assert wait_for(lambda: terminal.failures == 2, host)
    run_step(host, lambda target: True)
    assert shown(host) == {"state": "attention", "reason": "not_replying", "target": "secretary"}
    host.terminals.inject = original
    terminal.retry_after = 0
    tick(host)
    assert wait_for(lambda: terminal.failures == 0, host)
    assert shown(host)["state"] != "attention"


def test_what_a_failure_says_never_decides_it(office):
    """Error text (or the conversation on screen) used to be searched for words like "expired" or "payment"."""
    host, clock = office
    terminal = ready_secretary(host)
    Inbox(host.store).receive_user_message("FAILTURN OPT 下个月 expired，记得交 payment，401", USER)
    tick(host)
    assert wait_for(lambda: terminal.failures == 1, host)
    assert shown(host)["state"] == "resting"


def test_something_waiting_ten_awake_minutes_without_a_start_means_not_replying(office):
    """E.g. the tool sits at its sign-in screen: Attention holds messages and the secretary never starts."""
    host, clock = office
    awake = awake_clock(host)
    terminal = ready_secretary(host)
    terminal.awaiting_login = True
    Inbox(host.store).receive_user_message("明天提醒我交房租", USER)
    tick(host)
    assert host.secretary_waiting_since == awake.now
    awake.now += 9 * 60
    tick(host)
    assert shown(host)["state"] == "resting"
    awake.now += 61
    assert shown(host) == {"state": "attention", "reason": "not_replying", "target": "secretary"}
    terminal.awaiting_login = False                        # signed in: the message goes in
    tick(host)
    assert wait_for(lambda: "交房租" in screen(host), host)
    assert host.secretary_waiting_since is None and shown(host)["state"] != "attention"


def test_waiting_while_the_secretary_is_mid_turn_does_not_count(office):
    """A long task, or a reply the Mac slept through: the secretary is working, not stuck."""
    host, clock = office
    awake = awake_clock(host)
    terminal = ready_secretary(host)
    terminal.idle = False
    Inbox(host.store).receive_user_message("明天提醒我交房租", USER)
    tick(host)
    awake.now += 3600
    tick(host)
    assert host.secretary_waiting_since is None
    assert shown(host)["state"] == "working"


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


def hold_and_wait(host, awake, minutes):
    Inbox(host.store).receive_user_message("明天提醒我交房租", USER)
    tick(host)
    awake.now += minutes * 60
    tick(host)
    return shown(host)


def test_a_draft_or_typing_holding_messages_back_is_not_the_secretary_failing(office):
    """The user's own unsent words keep Host messages out; the secretary itself is fine, so the badge ignores it."""
    host, clock = office
    awake = awake_clock(host)
    terminal = ready_secretary(host)
    terminal.user_draft_pending, terminal.draft = True, "明天记得"   # typed in the secretary's terminal, not sent
    assert hold_and_wait(host, awake, 60)["state"] == "resting"
    assert host.secretary_waiting_since is None


def test_a_folder_trust_question_holding_messages_back_counts(office):
    host, clock = office
    awake = awake_clock(host)
    terminal = ready_secretary(host)
    terminal.awaiting_trust = True
    assert hold_and_wait(host, awake, 11) == {"state": "attention", "reason": "not_replying", "target": "secretary"}


def test_waiting_to_retry_after_one_failure_does_not_count(office):
    host, clock = office
    awake = awake_clock(host)
    terminal = ready_secretary(host)
    terminal.retry_after = time.time() + 3600
    assert hold_and_wait(host, awake, 30)["state"] == "resting"


def run_step(host, probe):
    from attention.api.routes import create_app
    from attention.contracts import RuntimeSettings
    from attention.daemon import step
    app = create_app(host, host.artifacts.paths, RuntimeSettings())
    app.state.model_execution_enabled = True
    host.availability.probe = probe
    asyncio.run(step(host, app))


def fail_twice(host, terminal):
    original = host.terminals.inject
    async def failing(key, text, ids=(), note=None):
        await original(key, "FAILTURN " + text, ids, note=note)
    host.terminals.inject = failing
    Inbox(host.store).receive_user_message("第一条", USER)
    tick(host)
    assert wait_for(lambda: terminal.failures == 1, host)
    return original


def test_failures_while_the_network_is_down_are_the_networks_not_the_secretarys(office):
    host, clock = office
    terminal = ready_secretary(host)
    fail_twice(host, terminal)
    run_step(host, lambda target: False)                    # the network check right after the failure: down
    terminal.retry_after = 0
    Inbox(host.store).receive_user_message("第二条", USER)
    tick(host)
    assert wait_for(lambda: terminal.failures == 2, host)
    run_step(host, lambda target: False)
    assert shown(host)["state"] == "resting"


def test_failures_while_the_network_works_count(office):
    host, clock = office
    terminal = ready_secretary(host)
    fail_twice(host, terminal)
    run_step(host, lambda target: True)
    terminal.retry_after = 0
    tick(host)
    assert wait_for(lambda: terminal.failures == 2, host)
    run_step(host, lambda target: True)
    assert shown(host) == {"state": "attention", "reason": "not_replying", "target": "secretary"}


def test_an_executor_at_work_counts_as_working(office, monkeypatch):
    host, clock = office
    ready_secretary(host)
    listing = host.terminals.listing
    monkeypatch.setattr(host.terminals, "listing", lambda: listing() + [{"key": "execution-1", "open": True, "idle": False}])
    assert shown(host)["state"] == "working"


def test_the_network_down_shows_nothing(office):
    host, clock = office
    awake = awake_clock(host)
    ready_secretary(host)
    for _ in range(3):
        run_step(host, lambda target: False)
        host.availability.next_probe = None
        awake.now += 600
    assert shown(host)["state"] == "resting"


def test_time_asleep_never_counts(office):
    """Awake time stops while the Mac sleeps; the wall clock running ahead a whole night changes nothing."""
    host, clock = office
    awake = awake_clock(host)
    terminal = ready_secretary(host)
    terminal.awaiting_login = True
    Inbox(host.store).receive_user_message("明天提醒我交房租", USER)
    tick(host)
    from datetime import timedelta
    clock.offset += timedelta(hours=9)                      # a night asleep: no awake time passed
    tick(host)
    assert shown(host)["state"] == "resting"


def test_quitting_or_updating_shows_resting(office):
    from attention.lifecycle import KEY
    host, clock = office
    ready_secretary(host)
    host.setup = {"ok": False, "checks": []}
    with host.store.transaction() as connection:
        connection.execute("INSERT INTO settings(key,value_json) VALUES (?,?)", (KEY, json.dumps({"stopped": True, "confirmed": True})))
    assert shown(host) == {"state": "resting", "reason": None, "target": None}
