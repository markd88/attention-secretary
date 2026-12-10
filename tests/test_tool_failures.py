"""Real failures are read, not probed: temporary ones are retried quietly, lasting ones send the user to the terminal."""
from types import SimpleNamespace

import time

from attention.agents.preflight import failure_kind
from test_secretary_terminal import office, tick, wait_for, screen  # noqa: F401  (fixture)


def test_failures_are_sorted_into_temporary_and_lasting():
    assert failure_kind("API Error: 502 Could not reach the gateway. This is a server-side issue, usually temporary") == "temporary"
    assert failure_kind("fetch failed ECONNRESET") == "temporary"
    assert failure_kind("API Error: 401 Invalid API key · Please run /login") == "lasting"
    assert failure_kind("Your credit balance is too low") == "lasting"
    assert failure_kind("■ unexpected status 403 Forbidden: subscription required") == "lasting"


def test_a_lasting_failure_on_the_secretary_is_reported_and_cleared_by_its_next_good_turn(office, monkeypatch):
    """Attention doesn't diagnose it (the tool says what's wrong in the secretary's terminal) and doesn't stop the
    secretary; it only reports that the user is needed, and forgets it once a turn finishes normally."""
    host, clock = office
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    monkeypatch.setattr(type(host), "tools_available", lambda self: {"claude": True, "codex": True})
    secretary = host.terminals.get("secretary")
    host._terminal_turn_failure(secretary, "API Error: 502 Could not reach the gateway; usually temporary")
    assert host.trouble is None                                       # temporary: retried quietly, nothing shown
    host._terminal_turn_failure(secretary, "API Error: 401 Invalid API key · Please run /login")
    assert host.trouble["other_tool"] == "Codex" and "401" in host.trouble["detail"]
    assert host.setup is None or host.setup["ok"]                     # the secretary is not blocked
    host._terminal_turn_end(secretary, {})                            # the same failed turn ending: not a recovery
    assert host.trouble is not None
    host.trouble["at"] = time.time() - 60
    host._terminal_turn_end(secretary, {})                            # a later turn finished normally
    assert host.trouble is None
    worker = SimpleNamespace(key="execution-1", tool="claude")
    host._terminal_turn_failure(worker, "401 unauthorized")           # a task's own tab shows its error itself
    assert host.trouble is None


def test_a_codex_error_line_ends_the_turn_and_is_reported(office):
    host, clock = office
    seen = []
    host.terminals.on_turn_failure = lambda terminal, text: seen.append(text)
    terminal = SimpleNamespace(tool="codex", idle=False, retry_after=0, codex_hooks=False, buffer=bytearray(), base=0,
                               _tail="", awaiting_trust=False, typed="", master=-1, last_activity=0,
                               key="secretary", failures=0, inflight=[], delivery_id=None, ended_early=False)
    host.terminals._observe(terminal, "■ unexpected status 401 Unauthorized: token expired\r\n".encode())
    assert terminal.idle and terminal.retry_after > 0 and "401" in seen[0]
