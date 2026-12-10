"""What the secretary's badge says: working, resting, or the user is needed.

Attention starts the AI tool; what happens inside it (sign-in, quota, model) the tool says in the secretary's
terminal. So only two things need the user, and Attention sees both itself, without reading error text:
- not_started: the tool can't be started (missing, too old, no tool chosen), it quits right after starting, or the
  secretary's terminal has been missing for a while although Attention should be running it.
- not_replying: the secretary's turns keep failing while the network works, or something has waited a long time
  because the secretary is stuck (sign-in screen, folder-trust question).
Time is awake time (it stops while the Mac sleeps), so sleeping never counts as waiting.
"""
from __future__ import annotations

import time

NOT_STARTED_AFTER = 90   # awake seconds the secretary's terminal may be missing (a restart takes well under this)
WAIT_LIMIT = 600         # awake seconds something may wait for the secretary without it starting to work on it
FAILURES_SHOWN = 2       # failed turns in a row (one is common: a network blip, a busy service)
# Why Host messages can't go in (terminals._hold_reason) that mean the secretary is stuck: its tool sits at the sign-in
# screen or the folder-trust question, or never got past starting. Not: the user's draft or typing, the secretary
# mid-turn, the wait before retrying a failed turn (FAILURES_SHOWN covers failures).
STUCK_HOLDS = {"login", "trust", "settling", "starting"}


def awake(host) -> float:
    return getattr(host, "monotonic", time.monotonic)()


def compute(host, enabled: bool) -> dict:
    from attention.lifecycle import stopped
    now = awake(host)
    terminals = getattr(host, "terminals", None)
    working = bool(terminals is not None and terminals.available()
                   and any(t["open"] and not t["idle"] for t in terminals.listing()))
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
    waiting = getattr(host, "secretary_waiting_since", None)
    if (getattr(host, "secretary_failures", 0) >= FAILURES_SHOWN
            or (waiting is not None and now - waiting >= WAIT_LIMIT)):
        return {"state": "attention", "reason": "not_replying", "target": "secretary"}
    return resting


def track(host, enabled: bool):
    """Called on every Host loop step: log each change, with the rule that caused it."""
    shown = compute(host, enabled)
    key = (shown["state"], shown["reason"])
    if key != getattr(host, "_shown_status", None):
        host._shown_status = key
        from attention.eventlog import of
        missing, waiting = getattr(host, "secretary_missing_since", None), getattr(host, "secretary_waiting_since", None)
        of(host).record("secretary_status", state=shown["state"], reason=shown["reason"],
                        failures=getattr(host, "secretary_failures", 0), quick_exits=getattr(host, "_quick_exits", 0),
                        missing_secs=round(awake(host) - missing) if missing is not None else None,
                        waiting_secs=round(awake(host) - waiting) if waiting is not None else None)
    return shown
