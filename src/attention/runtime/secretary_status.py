"""What the secretary's badge says: working, resting, or the user is needed.

Attention starts the AI tool; what happens inside it (sign-in, quota, model, network) Attention doesn't diagnose. Two
things need the user:
- not_started: the tool can't be started (missing, too old, no tool chosen), it quits right after starting, or the
  secretary's terminal has been missing for a while although Attention should be running it.
- not_replying: judged by the outcome only. Something for the secretary is owed (waiting to go in, or given to a turn
  that failed) and OWED_LIMIT awake seconds have passed with the secretary idle: whatever the cause (failed turns,
  sign-in screen, no network, a message that never got in), it isn't getting better by itself. The clock pauses while
  the secretary is mid-turn (it is working) or the user has an unsent draft in its terminal (the user's own doing,
  and visible). It clears when the secretary ends a turn normally with nothing left waiting.
- waiting_on_you: the secretary stopped mid-turn for the user's answer (a question menu, a permission prompt), as
  Claude's Notification hook says. Until the user answers it would otherwise look like working for good.
Time is awake time (it stops while the Mac sleeps), so sleeping never counts.
"""
from __future__ import annotations

import time

NOT_STARTED_AFTER = 90   # awake seconds the secretary's terminal may be missing (a restart takes well under this)
OWED_LIMIT = 900         # awake seconds something may stay owed with the secretary idle (enough for several retries)
DRAFT_STALE = 900        # seconds a draft may sit untouched and still pause the clock (it still holds Host messages out)


def awake(host) -> float:
    return getattr(host, "monotonic", time.monotonic)()


def _paused(host) -> bool:
    from attention.agents.terminals import SECRETARY
    terminals = getattr(host, "terminals", None)
    terminal = terminals.get(SECRETARY) if terminals is not None else None
    if terminal is None:
        return False
    mid_turn = bool(getattr(terminal, "prompted", False)) and not terminal.idle
    # The user's unsent draft is their doing and on screen; but one untouched for long may be one the Host wrongly
    # thinks is there, and must not hide a stuck secretary for good.
    draft = (bool(getattr(terminal, "user_draft_pending", False))
             and time.time() - getattr(terminal, "last_user_input", 0.0) < DRAFT_STALE)
    return mid_turn or draft


def account(host):
    """Called on every Host loop step: add the awake time since the last step to owed_secs, or clear it."""
    now = awake(host)
    # The time since the last step counts by what the secretary was doing then (a retry may have just gone in).
    last, was_paused = getattr(host, "_owed_checked", None), getattr(host, "_owed_paused", True)
    host._owed_checked, host._owed_paused = now, _paused(host)
    if not (hasattr(host, "secretary_owes") and host.secretary_owes()):
        host.owed_secs = 0.0
        return
    if last is not None and not was_paused:
        host.owed_secs = getattr(host, "owed_secs", 0.0) + max(0.0, now - last)


def compute(host, enabled: bool) -> dict:
    from attention.agents.terminals import SECRETARY
    from attention.lifecycle import stopped
    now = awake(host)
    terminals = getattr(host, "terminals", None)
    working = bool(terminals is not None and terminals.available()
                   and any(t["open"] and not t["idle"] and not t.get("waiting_on_user") for t in terminals.listing()))
    resting = {"state": "working" if working else "resting", "reason": None, "target": None}
    if stopped(host):
        return resting   # quitting or updating: work resumes when Attention opens again
    setup = getattr(host, "setup", None)
    missing = getattr(host, "secretary_missing_since", None)
    # Where a click goes: the start check says why the tool can't start; Settings is where a tool is chosen; otherwise
    # the secretary's terminal shows what the tool printed.
    if getattr(host.adapter, "profile", None) is None or not enabled:
        return {"state": "attention", "reason": "not_started", "target": "settings"}
    if setup is not None and not setup.get("ok"):
        return {"state": "attention", "reason": "not_started", "target": "setup"}
    if getattr(host, "_quick_exits", 0) >= 2 or (missing is not None and now - missing >= NOT_STARTED_AFTER):
        return {"state": "attention", "reason": "not_started", "target": "secretary"}
    secretary = terminals.get(SECRETARY) if terminals is not None else None
    if secretary is not None and secretary.alive() and getattr(secretary, "waiting_on_user", False):
        return {"state": "attention", "reason": "waiting_on_you", "target": "secretary"}
    if getattr(host, "owed_secs", 0.0) >= OWED_LIMIT:
        return {"state": "attention", "reason": "not_replying", "target": "secretary"}
    return resting


def track(host, enabled: bool):
    """Called on every Host loop step: log each change, with the rule that caused it."""
    account(host)
    shown = compute(host, enabled)
    key = (shown["state"], shown["reason"])
    if key != getattr(host, "_shown_status", None):
        host._shown_status = key
        from attention.eventlog import of
        missing = getattr(host, "secretary_missing_since", None)
        of(host).record("secretary_status", state=shown["state"], reason=shown["reason"],
                        owed_secs=round(getattr(host, "owed_secs", 0.0)),
                        failed_unhandled=getattr(host, "secretary_failed_unhandled", False),
                        quick_exits=getattr(host, "_quick_exits", 0),
                        missing_secs=round(awake(host) - missing) if missing is not None else None)
    return shown
