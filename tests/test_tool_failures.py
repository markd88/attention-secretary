"""Real failures are read, not probed: a failed turn ends, and its Host messages wait to be tried again."""
from types import SimpleNamespace

from test_secretary_terminal import office, tick, wait_for, screen  # noqa: F401  (fixture)


def test_a_codex_error_line_ends_the_turn_and_is_reported(office):
    host, clock = office
    seen = []
    host.terminals.on_turn_failure = lambda terminal, text: seen.append(text)
    terminal = SimpleNamespace(tool="codex", idle=False, retry_after=0, codex_hooks=False, buffer=bytearray(), base=0,
                               _tail="", awaiting_trust=False, typed="", master=-1, last_activity=0,
                               key="secretary", failures=0, inflight=[], delivery_id=None, ended_early=False)
    host.terminals._observe(terminal, "■ unexpected status 401 Unauthorized: token expired\r\n".encode())
    assert terminal.idle and terminal.retry_after > 0 and "401" in seen[0]
