"""How a Codex turn ended is read from Codex's own session record.

Found 2026-12-15 with codex-cli 0.177.4 against a local server: for a failed turn Codex runs neither the Stop hook nor
`notify`, only writes `task_complete` with an error. Attention knew a few error lines on screen; any other ("■ We're
currently experiencing high demand…", "■ Your access token could not be refreshed…") looked busy for 90 quiet seconds
and then counted as done, its messages crossed off. And Codex names each new task in a side session whose `notify`
comes first: without hooks, its ID was taken for the task's own."""
from datetime import datetime, timezone
import json
import time

import pytest

from attention.agents import codex
from attention.agents.terminals import SECRETARY
from attention.runtime.inbox import Inbox
from test_secretary_terminal import USER, events_of_kind, office, ready_secretary, tick, wait_for  # noqa: F401  (fixture)

OURS, SIDE, OTHER = (f"01a27c6{n}-8418-7343-add2-1e0111da7093" for n in "def")
BUSY = {"message": "We’re currently experiencing high demand, which may cause temporary errors.",
        "codex_error_info": "internal_server_error"}
EXPIRED = {"message": "Your access token could not be refreshed. Please log out and sign in again.",
           "codex_error_info": "unauthorized"}
REFUSED = {"message": "unexpected status 401 Unauthorized", "codex_error_info": {"http_connection_failed": {"http_status_code": 401}}}


def stamp(offset=0.0):
    return datetime.fromtimestamp(time.time() + offset, timezone.utc).isoformat().replace("+00:00", "Z")


WORDS = "整理报销材料"      # what Attention gave the session first, by which its record is told from others


def start_record(home, session, cwd, offset=0.0, source="cli"):
    day = home / "sessions/2026/12/15"
    day.mkdir(parents=True, exist_ok=True)
    path = day / f"rollout-2026-12-15T17-18-01-{session}.jsonl"
    path.write_text(json.dumps({"timestamp": stamp(offset), "type": "session_meta", "payload": {
        "id": session, "timestamp": stamp(offset), "cwd": str(cwd), "source": source}}) + "\n" + json.dumps({"timestamp": stamp(offset), "type": "response_item", "payload": {
            "type": "message", "role": "user", "content": [{"type": "input_text", "text": WORDS}]}}) + "\n")
    return path


def complete(path, turn="t1", error=None, offset=0.0):
    with path.open("a") as record:
        record.write(json.dumps({"timestamp": stamp(offset), "type": "event_msg", "payload": {
            "type": "task_complete", "turn_id": turn, "last_agent_message": None, **({"error": error} if error else {})}}) + "\n")


@pytest.fixture
def case(office, tmp_path):
    """The secretary's terminal as a Codex session that is working on something, with its record."""
    host, _ = office
    terminal = ready_secretary(host)
    host.terminals.poll()
    terminal.tool, terminal.codex_hooks, terminal.idle, terminal.prompted = "codex", True, False, True
    terminal.codex_env, terminal.cwd = {"CODEX_HOME": str(tmp_path / "codex")}, tmp_path
    terminal.session_id, terminal.first_words = OURS, WORDS
    terminal.last_hook_at = terminal.last_activity = time.time()
    return host, terminal, start_record(tmp_path / "codex", OURS, tmp_path)


@pytest.mark.parametrize("error,signed_out", [(BUSY, False), (EXPIRED, True), (REFUSED, True)])
def test_a_failed_turn_is_read_from_the_record(case, error, signed_out):
    host, terminal, record = case
    complete(record, error=error)
    host.terminals.poll()
    assert terminal.idle and terminal.failures == 1 and terminal.awaiting_login is signed_out
    host.terminals.poll()
    assert terminal.failures == 1                                  # once


def test_its_message_is_not_counted_as_handled(case):
    host, terminal, record = case
    terminal.tool, terminal.idle = "claude", True
    Inbox(host.store).receive_user_message("SILENT 明天提醒我交房租", USER)
    host.terminals.on_turn_end = None
    original = host.terminals._read_hooks
    host.terminals._read_hooks = lambda terminal: None             # Codex reports nothing for a failed turn
    tick(host)
    assert wait_for(lambda: terminal.delivery_id is not None, host)
    terminal.hook_offset = terminal.hook_file.stat().st_size
    terminal.tool, terminal.idle, terminal.session_id = "codex", False, OURS
    complete(record, error=BUSY)
    host.terminals._read_hooks = original
    host.terminals.poll()
    assert terminal.failures == 1 and len(events_of_kind(host, "delivery.unconfirmed")) == 1


def test_a_failure_seen_on_screen_and_in_the_record_counts_once(case):
    host, terminal, record = case
    host.terminals._observe(terminal, "■ unexpected status 401 Unauthorized: nope\r\n".encode())
    assert not terminal.idle                                       # the record is about to say it, with the reason
    complete(record, error=REFUSED)
    host.terminals.poll()
    assert terminal.failures == 1 and terminal.awaiting_login


def test_an_error_on_screen_waits_for_a_record_not_found_yet(case):
    host, terminal, record = case
    terminal.session_id, terminal.codex_hooks, terminal.opened_at = None, False, time.time() - 5
    terminal.codex_looked_at = time.time()                         # looked a moment ago: nothing there yet
    host.terminals._observe(terminal, "■ unexpected status 401 Unauthorized: nope\r\n".encode())
    complete(record, error=REFUSED)
    host.terminals.poll()
    assert not terminal.idle
    terminal.codex_looked_at = 0
    host.terminals.poll()
    assert terminal.failures == 1 and terminal.awaiting_login and terminal.session_id == OURS


def test_the_screen_still_counts_when_the_record_says_nothing(case):
    host, terminal, record = case
    host.terminals._observe(terminal, "■ unexpected status 503 Service Unavailable\r\n".encode())
    terminal.screen_error = (terminal.screen_error[0], time.time() - 60)
    host.terminals.poll()
    assert terminal.idle and terminal.failures == 1
    complete(record, error=BUSY, offset=-1)                        # written late, about that same turn
    terminal.idle = False
    host.terminals.poll()
    assert terminal.failures == 1 and not terminal.idle


def test_errors_from_before_this_session_was_opened_are_history(case):
    host, terminal, record = case
    terminal.opened_at = time.time()
    complete(record, error=EXPIRED, offset=-3600)
    host.terminals.poll()
    assert not terminal.idle and terminal.failures == 0


def test_a_turn_that_ended_well_is_left_to_the_hook(case):
    host, terminal, record = case
    complete(record)
    host.terminals.poll()
    assert not terminal.idle and terminal.failures == 0


def test_a_half_written_line_is_read_once_it_is_whole(tmp_path):
    record = start_record(tmp_path, OURS, tmp_path)
    complete(record, error=BUSY)
    whole = record.read_bytes()
    record.write_bytes(whole[:-30])
    failed, offset = codex.failed_turns(record, 0)
    assert failed == []
    record.write_bytes(whole)
    assert [turn["turn_id"] for turn in codex.failed_turns(record, offset)[0]] == ["t1"]


def told(terminal, session, turn):
    with open(terminal.hook_file, "a") as log:
        log.write(json.dumps({"type": "agent-turn-complete", "thread-id": session, "turn-id": turn}) + "\n")


def test_the_side_session_that_names_a_task_is_not_the_task(case, tmp_path):
    host, terminal, record = case
    terminal.session_id, terminal.codex_hooks, terminal.opened_at = None, False, time.time() - 5
    told(terminal, SIDE, "s1")                                     # it has no record of its own, and finishes first
    host.terminals.poll()
    assert not terminal.idle and terminal.session_id in (None, OURS)
    told(terminal, OURS, "t1")
    host.terminals.poll()
    assert terminal.idle and terminal.session_id == OURS


def test_a_first_turn_that_fails_without_hooks_is_found_by_its_folder(case, tmp_path):
    host, terminal, record = case
    terminal.session_id, terminal.codex_hooks, terminal.opened_at = None, False, time.time() - 5
    complete(record, error=EXPIRED)
    host.terminals.poll()
    assert terminal.failures == 1 and terminal.session_id == OURS


def test_two_sessions_it_could_be_are_not_guessed_between(tmp_path):
    env, since = {"CODEX_HOME": str(tmp_path)}, time.time() - 5
    record = start_record(tmp_path, OURS, tmp_path, source="vscode")     # Codex's own window says either
    start_record(tmp_path, SIDE, tmp_path / "elsewhere")
    assert codex.new_session(env, tmp_path, since) == record
    other = start_record(tmp_path, OTHER, tmp_path)
    assert codex.new_session(env, tmp_path, since) is None
    assert codex.new_session(env, tmp_path, since, taken={OTHER}) == record
    start_record(tmp_path, OTHER, tmp_path, source={"subagent": "x"})
    assert codex.new_session(env, tmp_path, since) == record and other.exists()
