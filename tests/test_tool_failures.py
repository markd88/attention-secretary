"""Real failures are read, not probed: temporary ones are retried quietly, lasting ones are explained to the user."""
from types import SimpleNamespace

from attention.agents.preflight import classify_for, failure_kind
from test_secretary_terminal import office, tick, wait_for, screen  # noqa: F401  (fixture)


def test_failures_are_sorted_into_temporary_and_lasting():
    assert failure_kind("API Error: 502 Could not reach the gateway. This is a server-side issue, usually temporary") == "temporary"
    assert failure_kind("fetch failed ECONNRESET") == "temporary"
    assert failure_kind("API Error: 401 Invalid API key · Please run /login") == "lasting"
    assert failure_kind("Your credit balance is too low") == "lasting"
    assert failure_kind("■ unexpected status 403 Forbidden: subscription required") == "lasting"
    assert "codex login" in classify_for("401 unauthorized", "codex")[1]


def test_a_lasting_failure_on_the_secretary_is_shown_with_the_other_tool(office, monkeypatch):
    host, clock = office
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    monkeypatch.setattr(type(host), "tools_available", lambda self: {"claude": True, "codex": True})
    secretary = host.terminals.get("secretary")
    host._terminal_turn_failure(secretary, "API Error: 502 Could not reach the gateway; usually temporary")
    assert host.setup is None or host.setup["ok"]                     # temporary: retried quietly, nothing shown
    host._terminal_turn_failure(secretary, "API Error: 401 Invalid API key · Please run /login")
    assert host.setup["ok"] is False and "登录" in host.setup["summary"]
    assert "Codex" in host.setup["fix"]                               # the other tool is offered
    worker = SimpleNamespace(key="execution-1", tool="claude")
    host.setup = None
    host._terminal_turn_failure(worker, "401 unauthorized")           # a task's own tab shows its error itself
    assert host.setup is None


def test_a_codex_error_line_ends_the_turn_and_is_reported(office):
    host, clock = office
    seen = []
    host.terminals.on_turn_failure = lambda terminal, text: seen.append(text)
    terminal = SimpleNamespace(tool="codex", idle=False, retry_after=0, codex_hooks=False, buffer=bytearray(), base=0,
                               _tail="", awaiting_trust=False, typed="", master=-1, last_activity=0)
    host.terminals._observe(terminal, "■ unexpected status 401 Unauthorized: token expired\r\n".encode())
    assert terminal.idle and terminal.retry_after > 0 and "401" in seen[0]
