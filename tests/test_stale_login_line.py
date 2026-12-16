"""When Attention thinks the tool isn't signed in, and how it finds out that it is.

User 2026-12-15: signed in again and the secretary answering, yet every message was held back: the old "Login expired ·
Please run /login" stays in the conversation and was read again on each redraw. An expired login is now taken only from
Claude's own report of the failed turn (error "authentication_failed"), and a held session is tried again by itself."""
import json
import time

import pytest

from attention.agents import terminals as terminals_module
from attention.agents.terminals import SECRETARY
from attention.runtime.inbox import Inbox
from test_secretary_terminal import USER, office, screen, tick, wait_for  # noqa: F401  (fixture)
import test_tool_switch

EXPIRED = " ❯ 09:05 例行检查  Login expired · Please run /login "
MENU = " ❯ /login  Login  Select login method:  ❯ 1. Claude account with subscription  esc to cancel"
FOOTER = " ❯   ⏵⏵ auto mode on (shift+tab to cycle)  Not logged in · Run /login"


def ready(host):
    terminal = test_tool_switch.ready(host)
    terminal.answered = terminal.prompted = True
    return terminal


def see(host, terminal, text):
    host.terminals._observe(terminal, text.encode())


def told(host, terminal, kind, **more):
    with open(terminal.hook_file, "a") as log:
        log.write(json.dumps({"hook_event_name": kind, "session_id": terminal.session_id, **more}) + "\n")
    host.terminals.poll()


def held(host, terminal):
    return host.terminals._hold_reason(terminal) == "login"


def expire(host, terminal):
    terminal.idle = False
    told(host, terminal, "StopFailure", error="authentication_failed", last_assistant_message="Login expired · Please run /login")


def test_the_words_on_screen_never_mean_an_expired_login(office):
    host, _ = office
    terminal = ready(host)
    for idle in (True, False):
        terminal.idle = idle
        see(host, terminal, EXPIRED)
        assert not terminal.awaiting_login
    terminal.prompted = terminal.answered = False                                    # a session just resumed
    see(host, terminal, EXPIRED)
    assert not terminal.awaiting_login


def test_only_claudes_own_label_means_an_expired_login(office):
    host, _ = office
    terminal = ready(host)
    terminal.idle = False
    see(host, terminal, EXPIRED)                                                     # the old line, drawn again…
    told(host, terminal, "StopFailure", error="server_error")                        # …just as the network fails
    assert not terminal.awaiting_login
    expire(host, terminal)
    assert terminal.awaiting_login and held(host, terminal)


@pytest.mark.parametrize("signed_in", ["screen", "notice", "answer"])
def test_signing_in_again_lets_messages_through(office, signed_in):
    host, _ = office
    terminal = ready(host)
    expire(host, terminal)
    if signed_in == "screen":
        see(host, terminal, "/login  Login successful")
    elif signed_in == "notice":
        told(host, terminal, "Notification", notification_type="auth_success")
    else:                                                                            # signed in somewhere else
        terminal.idle = False
        told(host, terminal, "Stop")
    assert not terminal.awaiting_login and not held(host, terminal)


def test_a_held_session_is_tried_again_and_recovers(office):
    """Signed in in another terminal: nothing here says so, and nobody types. The next message finds out."""
    host, _ = office
    terminal = ready(host)
    expire(host, terminal)
    Inbox(host.store).receive_user_message("明天提醒我交房租", USER)
    tick(host)
    assert "交房租" not in screen(host)
    terminal.login_retry_at = terminal.retry_after = 0
    tick(host)
    assert wait_for(lambda: "交房租" in screen(host) and terminal.idle and not terminal.awaiting_login, host)


def test_still_signed_out_waits_again(office):
    host, _ = office
    terminal = ready(host)
    expire(host, terminal)
    terminal.login_retry_at = terminal.retry_after = 0
    assert not held(host, terminal)
    expire(host, terminal)
    assert held(host, terminal)
    assert terminal.login_retry_at - time.time() > terminals_module.LOGIN_RETRY - 5


def test_typing_while_the_login_is_expired_is_a_draft(office):
    """The input box is there, so a retry must not be typed into what the user is writing."""
    host, _ = office
    terminal = ready(host)
    expire(host, terminal)
    host.terminals.write(USER, SECRETARY, "写到一半".encode())
    assert terminal.user_draft_pending
    terminal.login_retry_at = terminal.retry_after = terminal.last_user_input = 0
    assert host.terminals._hold_reason(terminal) == "draft"


def open_menu(host, terminal):
    host.terminals.write(USER, SECRETARY, b"/login\r")
    see(host, terminal, MENU)
    assert terminal.awaiting_login
    terminal.last_user_input = terminal.retry_after = terminal.opened_at = 0


def test_nothing_is_ever_typed_into_the_open_login_menu(office):
    host, _ = office
    terminal = ready(host)
    expire(host, terminal)
    open_menu(host, terminal)
    assert terminal.login_retry_at == float("inf") and held(host, terminal)


def test_closing_the_menu_returns_to_what_it_was(office):
    host, _ = office
    terminal = ready(host)
    open_menu(host, terminal)
    see(host, terminal, "Login interrupted ❯")
    assert not terminal.awaiting_login                                               # was signed in all along
    expire(host, terminal)
    open_menu(host, terminal)
    see(host, terminal, "Login interrupted ❯")
    assert held(host, terminal) and terminal.login_retry_at < float("inf")           # still expired, tried later


def test_the_menus_words_in_an_answer_are_not_the_menu(office):
    host, _ = office
    terminal = ready(host)
    terminal.last_user_input = 0
    see(host, terminal, "打开后会看到 Select login method: 或 Sign in with ChatGPT，也可能是 Not logged in · Run /login")
    assert not terminal.awaiting_login


def test_a_message_sent_means_no_menu_is_open(office):
    host, _ = office
    terminal = ready(host)
    open_menu(host, terminal)
    told(host, terminal, "UserPromptSubmit", prompt="hi")
    assert not terminal.awaiting_login


def test_the_first_sign_in_screens_still_wait(office):
    host, _ = office
    terminal = ready(host)
    terminal.answered = False
    for text in (MENU, "1. Sign in with ChatGPT"):
        terminal.awaiting_login = False
        see(host, terminal, text)
        assert terminal.awaiting_login and terminal.login_retry_at == float("inf"), text
    terminal.awaiting_login, terminal._tail = False, ""
    see(host, terminal, "? for shortcuts" + FOOTER)                                  # signed out, at its input box
    first = terminal.login_retry_at
    assert terminal.awaiting_login and first < float("inf")
    see(host, terminal, FOOTER)                                                      # each redraw doesn't start over
    assert terminal.login_retry_at == first
