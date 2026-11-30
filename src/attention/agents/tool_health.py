"""Does a CLI really run? Finding the file is not enough: a broken install (a dangling Node, a half-finished update)
is still a file on PATH. `<tool> --version` is cheap and needs no login, so it tells "there and working" apart
from "there but broken". Results are cached per file, so polling the office page does not start a process each time."""
from __future__ import annotations

import re
import subprocess
import time
from pathlib import Path

OK_FOR = 300.0      # a working tool is looked at again after five minutes
BROKEN_FOR = 20.0   # a broken one sooner, so a fix shows up quickly
TIMEOUT = 15
VERSION = re.compile(r"\d+\.\d+")

_cache: dict[tuple, tuple[float, bool]] = {}


def runs(cli: Path | str | None, env: dict | None = None, run=subprocess.run, now=time.monotonic) -> bool:
    if cli is None:
        return False
    path = Path(cli)
    try:
        stat = path.stat()
    except OSError:
        return False
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    cached = _cache.get(key)
    if cached is not None and now() < cached[0]:
        return cached[1]
    try:
        result = run([str(path), "--version"], capture_output=True, text=True, timeout=TIMEOUT,
                     stdin=subprocess.DEVNULL, env=env or None)
        ok = result.returncode == 0 and bool(VERSION.search(result.stdout or ""))
    except (OSError, subprocess.SubprocessError, ValueError):
        ok = False
    _cache[key] = (now() + (OK_FOR if ok else BROKEN_FOR), ok)
    return ok


def forget() -> None:
    _cache.clear()
