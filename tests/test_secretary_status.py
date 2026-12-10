"""The secretary's badge: working, resting, or one of two things Attention sees itself that need the user."""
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
    assert shown(host)["state"] == "resting"              # one failure is common: a blip, a busy service
    original = host.terminals.inject
    async def failing(key, text, ids=(), note=None):
        await original(key, "FAILTURN " + text, ids, note=note)
    host.terminals.inject = failing
    terminal.retry_after = 0
    tick(host)
    assert wait_for(lambda: terminal.failures == 2, host)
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
