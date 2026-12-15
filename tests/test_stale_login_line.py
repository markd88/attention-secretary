"""User 2026-12-15: signed in again and the secretary answering, yet Attention held every message back and said
"hasn't been able to reply". The old "Login expired · Please run /login" stays in the conversation, and each redraw
(idle compaction, a resumed session) was read as "not signed in". Only a turn that just failed on it counts."""
import json

from attention.agents.terminals import SECRETARY
from test_secretary_terminal import office, wait_for  # noqa: F401  (fixture)
from test_tool_switch import ready

EXPIRED = " ❯ 09:05 例行检查  Login expired · Please run /login "


def see(host, terminal, text):
    host.terminals._observe(terminal, text.encode())


def ended(host, terminal, kind):
    with open(terminal.hook_file, "a") as log:
        log.write(json.dumps({"hook_event_name": kind, "session_id": terminal.session_id}) + "\n")
    host.terminals.poll()


def test_an_old_login_line_drawn_again_is_not_a_sign_in_screen(office):
    host, _ = office
    terminal = ready(host)
    see(host, terminal, EXPIRED + "/login Login successful 今天的列表更新好了")      # compacted while idle, redrawn at once
    see(host, terminal, EXPIRED)                                                     # or in pieces
    assert not terminal.awaiting_login and host.terminals._hold_reason(terminal) != "login"
    terminal.idle = False
    see(host, terminal, EXPIRED)                                                     # redrawn while it works
    assert not terminal.awaiting_login


def test_a_resumed_session_with_an_old_login_line_is_signed_in(office):
    host, _ = office
    terminal = ready(host)
    terminal.prompted, terminal.idle = False, False                                  # just opened
    see(host, terminal, EXPIRED)
    assert not terminal.awaiting_login


def test_a_turn_that_fails_on_an_expired_login_waits_for_the_user(office):
    host, _ = office
    terminal = ready(host)
    terminal.idle = False
    see(host, terminal, EXPIRED)
    ended(host, terminal, "StopFailure")
    assert terminal.awaiting_login and not host.terminals.can_inject(SECRETARY)
    see(host, terminal, EXPIRED + "/login Login successful")
    terminal.failed_at -= 60
    see(host, terminal, EXPIRED + "/login Login successful")
    assert not terminal.awaiting_login


def test_the_login_line_may_be_drawn_just_after_the_failure(office):
    host, _ = office
    terminal = ready(host)
    terminal.idle = False
    ended(host, terminal, "StopFailure")
    assert not terminal.awaiting_login
    see(host, terminal, EXPIRED)
    assert terminal.awaiting_login


def test_a_failure_after_signing_in_is_not_about_the_login(office):
    host, _ = office
    terminal = ready(host)
    terminal.idle = False
    see(host, terminal, EXPIRED + "/login Login successful  API Error: Connection error.")
    ended(host, terminal, "StopFailure")
    assert not terminal.awaiting_login


def test_a_normal_answer_proves_it_is_signed_in(office):
    """Signed in elsewhere (another terminal): nothing on this screen says so, but the secretary answers."""
    host, _ = office
    terminal = ready(host)
    terminal.awaiting_login, terminal.idle = True, False
    ended(host, terminal, "Stop")
    assert not terminal.awaiting_login


def test_the_first_sign_in_screens_still_wait(office):
    host, _ = office
    terminal = ready(host)
    for text in ("Select login method:", "? for shortcuts   Not logged in · Run /login", "1. Sign in with ChatGPT"):
        terminal.awaiting_login = False
        see(host, terminal, text)
        assert terminal.awaiting_login, text
