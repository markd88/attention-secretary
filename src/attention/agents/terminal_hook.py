"""Bounded Claude terminal hook ingress. Never treats a JSON substring as a Host prompt."""
from __future__ import annotations

import fcntl
import json
import math
import os
from pathlib import Path
import stat
import sys
import time

LIMIT = 256 * 1024
LOCK_WAIT = 5.0  # seconds; a stuck lock holder must never hold a turn up


def normalized(text):
    return " ".join(text.split()) if isinstance(text, str) else None


def _private_file(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > LIMIT:
        raise ValueError("Hook state must be a bounded owner-private regular file")


def handle(hook_file: Path, stream=None):
    """Serialize matching, one-time consumption and append; return only Claude's documented output."""
    stream = stream or sys.stdin
    raw = stream.read(LIMIT + 1)
    if len(raw.encode("utf-8")) > LIMIT:
        return None
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    # These fields are local receipts, never accepted from the caller.
    payload.pop("attention_delivery_id", None)
    payload.pop("attention_host_prompt", None)
    hook_file = Path(hook_file)
    if payload.get("hook_event_name") != "UserPromptSubmit":
        _append(hook_file, payload)   # a turn ending never waits for the lock: only prompts match a pending note
        return None
    pending = hook_file.with_suffix(".pending.json")
    lock = hook_file.with_suffix(".lock")
    output = None
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        _private_file(lock)
        if _lock(fd):
            try:
                _private_file(pending)
                note = json.loads(pending.read_text(encoding="utf-8"))
                expires = note.get("expires_at")
                valid_age = type(expires) in (int, float) and math.isfinite(expires) and time.time() <= expires <= time.time() + 300
                if not valid_age:
                    pending.unlink()
                elif (payload.get("hook_event_name") == "UserPromptSubmit"
                      and normalized(payload.get("prompt")) == note.get("prompt")
                      and (note.get("session_id") is None or payload.get("session_id") == note["session_id"])
                      and isinstance(note.get("delivery_id"), str)):
                    output = note["output"]
                    payload["attention_delivery_id"] = note["delivery_id"]
                    payload["attention_host_prompt"] = True
                    pending.unlink()
            except (OSError, ValueError, TypeError, KeyError):
                pass
        _append(hook_file, payload)
    finally:
        os.close(fd)
    return output


def _lock(fd, wait=None):
    """The lock, or False after LOCK_WAIT seconds (then the prompt is logged without matching a note)."""
    deadline = time.monotonic() + (LOCK_WAIT if wait is None else wait)
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.02)


def _append(hook_file, payload):
    log_fd = os.open(hook_file, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        # Log growth has a separate retention policy; validate ownership, not total history size.
        info = os.fstat(log_fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Hook log must be owner-private")
        with os.fdopen(log_fd, "a", encoding="utf-8", closefd=False) as log:
            log.write(json.dumps(payload, ensure_ascii=False) + "\n")
            log.flush()
    finally:
        os.close(log_fd)


def discard_pending(hook_file):
    """User input invalidates a pending Host note before it could match the user's text."""
    hook_file = Path(hook_file)
    lock = hook_file.with_suffix(".lock")
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        _private_file(lock)
        _lock(fd, wait=1.0)   # never block the Host on a stuck hook; removing the note is safe either way
        hook_file.with_suffix(".pending.json").unlink(missing_ok=True)
    finally:
        os.close(fd)


def main(hook_file):
    try:
        output = handle(Path(hook_file))
        if output is not None:
            print(json.dumps(output, ensure_ascii=False))
        return 0
    except (OSError, ValueError):
        # Hook failures must not fabricate context or print diagnostic data to the model.
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
