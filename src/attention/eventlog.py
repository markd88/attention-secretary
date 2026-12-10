"""A small local log of what the Host did and when, for finding out afterwards why something was slow or stuck.

One JSON object per line in `<data folder>/logs/events.log`, rotated at 2 MB with three old files kept. It records
times, names, ids and counts only, never content: no message text, nothing typed, no terminal output, no item text.
`record` enforces that: values are numbers, booleans, or short strings (longer strings are replaced by their length),
so a caller cannot write content by accident. Nothing here leaves the machine.
"""
from __future__ import annotations

import json
import logging
import logging.handlers
import os
import threading
import time
from pathlib import Path

MAX_BYTES = 2 * 1024 * 1024
BACKUPS = 3
SHORT = 80   # longer strings are content, not names or ids


def _safe(value):
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value if len(value) <= SHORT and "\n" not in value else {"chars": len(value)}
    if isinstance(value, (list, tuple)):
        return {"count": len(value)}
    return {"type": type(value).__name__}


class EventLog:
    def __init__(self, folder: Path | None):
        self.folder = folder
        self._logger = None
        self._lock = threading.Lock()

    def _open(self):
        if self._logger is not None or self.folder is None:
            return self._logger
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            os.chmod(self.folder, 0o700)
            handler = logging.handlers.RotatingFileHandler(self.folder / "events.log", maxBytes=MAX_BYTES,
                                                           backupCount=BACKUPS, encoding="utf-8")
        except OSError:
            self.folder = None   # can't write a log: carry on without one
            return None
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger = logging.getLogger(f"attention.events.{id(self)}")
        logger.propagate, logger.handlers = False, [handler]
        logger.setLevel(logging.INFO)
        self._logger = logger
        return logger

    def record(self, event: str, **fields) -> None:
        """Write one line. Never raises: a log must not break the thing it watches."""
        try:
            with self._lock:
                logger = self._open()
                if logger is None:
                    return
                now = time.time()
                line = {"t": round(now, 3), "time": time.strftime("%m-%d %H:%M:%S", time.localtime(now))
                        + f".{int(now % 1 * 1000):03d}", "event": event}
                line.update({key: _safe(value) for key, value in fields.items()})
                logger.info(json.dumps(line, ensure_ascii=False))
        except Exception:
            pass

    def close(self) -> None:
        if self._logger is not None:
            for handler in self._logger.handlers:
                handler.close()
            self._logger.handlers = []
            self._logger = None


NULL = EventLog(None)


def of(host) -> EventLog:
    """The host's log, or one that writes nothing (hosts built for tests without a data folder)."""
    return getattr(host, "events", None) or NULL
