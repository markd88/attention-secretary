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


def codex_terminal():
    return SimpleNamespace(tool="codex", idle=False, retry_after=0, codex_hooks=False, buffer=bytearray(), base=0,
                           _tail="", awaiting_trust=False, typed="", master=-1, last_activity=0,
                           key="secretary", failures=0, inflight=[], delivery_id=None, ended_early=False)


def test_a_codex_error_line_split_across_reads_is_still_seen(office):
    """Independent review 2026-12-10: the ■ line was matched one read at a time. Split between two reads (even inside
    the ■ character's bytes), the failure went unseen and the turn later counted as done, its messages crossed off."""
    host, clock = office
    seen = []
    host.terminals.on_turn_failure = lambda terminal, text: seen.append(text)
    line = "■ unexpected status 429 Too Many Requests\r\n".encode()
    for cut in (1, 2, 8, 20):     # inside ■'s three bytes, and inside the words
        terminal = codex_terminal()
        host.terminals._observe(terminal, line[:cut])
        assert not terminal.idle
        host.terminals._observe(terminal, line[cut:])
        assert terminal.idle and "429" in seen[-1], cut
    assert len(seen) == 4


def test_a_codex_error_is_reported_once(office):
    host, clock = office
    seen = []
    host.terminals.on_turn_failure = lambda terminal, text: seen.append(text)
    terminal = codex_terminal()
    host.terminals._observe(terminal, "■ unexpected status 503\r\n".encode())
    terminal.idle = False                      # the next turn starts
    host.terminals._observe(terminal, "working on it\r\n".encode())
    assert len(seen) == 1 and not terminal.idle
