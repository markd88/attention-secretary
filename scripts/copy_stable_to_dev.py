"""Give Attention Dev a copy of the real data, so trying a change feels like daily use.

Reads ~/.attention (the stable app's data) and never writes to it. Attention Dev's own data folder
~/.attention-dev is moved to the Trash first, never deleted. Paths the records keep that point into ~/.attention
are rewritten to point into ~/.attention-dev, so Dev never reads or writes the stable folder.

    .venv/bin/python scripts/copy_stable_to_dev.py            # stops Dev, copies, starts Dev again
    .venv/bin/python scripts/copy_stable_to_dev.py --no-start # leave Dev stopped afterwards
"""
from __future__ import annotations

import argparse
import fcntl
import os
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

STABLE, DEV = ".attention", ".attention-dev"
# Records, settings and results. Per-run state (runtime files, cli sessions) and the stable app's own backups stay
# behind: the Dev backend makes its own.
FOLDERS = ("secretary", "artifacts", "workspaces")
DEV_APP = Path("Applications/Attention Dev.app")
DEV_LABEL = "ai.attention.host.dev"


def dev_running(dev: Path) -> bool:
    lock = dev / "runtime/service.lock"
    if not lock.exists():
        return False
    with lock.open("a+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(handle, fcntl.LOCK_UN)
    return False


def rewrite_paths(db: sqlite3.Connection, old: str, new: str) -> int:
    """Point every stored path inside the stable folder at the same place inside the dev folder."""
    changed = 0
    tables = [name for (name, sql) in db.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        if "VIRTUAL TABLE" not in (sql or "").upper()]
    # A path inside the folder ("…/.attention/x"), the folder itself as a whole value, or quoted inside JSON.
    pairs = [(old + "/", new + "/"), (f'"{old}"', f'"{new}"')]
    for table in tables:
        for column in [row[1] for row in db.execute(f'PRAGMA table_info("{table}")')]:
            value = f'"{column}"'
            for a, b in pairs:
                value = f"replace({value}, '{a}', '{b}')"
            try:
                changed += db.execute(
                    f'UPDATE "{table}" SET "{column}" = CASE WHEN "{column}" = ? THEN ? ELSE {value} END '
                    f'WHERE typeof("{column}") = \'text\' AND ("{column}" = ? OR '
                    + " OR ".join(f'instr("{column}", ?) > 0' for _ in pairs) + ")",
                    (old, new, old, *[a for a, _ in pairs])).rowcount
            except sqlite3.DatabaseError:
                continue   # shadow tables of full-text indexes can't be updated directly
    left = sum(db.execute(f'SELECT count(*) FROM "{t}" WHERE CAST("{c}" AS TEXT) = ? OR instr(CAST("{c}" AS TEXT), ?) > 0 '
                          f'OR instr(CAST("{c}" AS TEXT), ?) > 0', (old, old + "/", f'"{old}"')).fetchone()[0]
               for t in tables for c in [row[1] for row in db.execute(f'PRAGMA table_info("{t}")')])
    if left:
        raise RuntimeError(f"{left} stored values still point into {old}")
    return changed


def copy_stable_to_dev(home: Path, trash: Path | None = None) -> dict:
    stable, dev = home / STABLE, home / DEV
    database = stable / "runtime/runtime.sqlite3"
    if not database.is_file():
        raise RuntimeError(f"No stable data at {stable}")
    if dev_running(dev):
        raise RuntimeError("Attention Dev is running; stop it first")
    previous = None
    if dev.exists():
        trash = trash or home / ".Trash"
        trash.mkdir(parents=True, exist_ok=True)
        previous = trash / f"attention-dev-{time.strftime('%Y%m%d-%H%M%S')}"
        shutil.move(str(dev), previous)
    try:
        (dev / "runtime").mkdir(parents=True, mode=0o700)
        os.chmod(dev, 0o700)
        target = dev / "runtime/runtime.sqlite3"
        # SQLite's own backup: a consistent copy even while the stable app keeps writing. Read-only on the source.
        # With no -wal file the stable app isn't running and nothing writes: open it immutable so SQLite doesn't
        # leave a fresh -wal behind in the stable folder.
        live = Path(str(database) + "-wal").exists()
        source = sqlite3.connect(database.as_uri() + ("?mode=ro" if live else "?mode=ro&immutable=1"), uri=True)
        copy = sqlite3.connect(target)
        try:
            source.backup(copy)
            changed = rewrite_paths(copy, str(stable), str(dev))
            copy.commit()
            if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("The copied database failed its integrity check")
            items = copy.execute("SELECT count(*) FROM business_records WHERE collection='items' AND archived=0").fetchone()[0] \
                if copy.execute("SELECT 1 FROM sqlite_master WHERE name='business_records'").fetchone() else None
        finally:
            copy.close(); source.close()
        os.chmod(target, 0o600)
        for name in FOLDERS:
            if (stable / name).is_dir():
                shutil.copytree(stable / name, dev / name, symlinks=True)
    except BaseException:
        shutil.rmtree(dev, ignore_errors=True)   # half a copy is worse than none; the old data is still in the Trash
        if previous:
            shutil.move(str(previous), dev)
        raise
    return {"dev": str(dev), "paths_rewritten": changed, "items": items,
            "previous_dev_data": str(previous) if previous else None}


def quit_dev_window(home: Path, run=subprocess.run) -> None:
    """Ask the Dev window app to quit; if it hangs or refuses, terminate exactly that program (it holds no data)."""
    try:
        done = run(["/usr/bin/osascript", "-e", 'if application "Attention Dev" is running then quit app "Attention Dev"'],
                   check=False, timeout=10, capture_output=True)
        if done.returncode == 0:
            return
    except subprocess.TimeoutExpired:
        pass
    program = str(home / DEV_APP / "Contents/MacOS/Attention").replace(".", "\\.")
    run(["/usr/bin/pkill", "-TERM", "-f", "^" + program + "$"], check=False, timeout=10)


def stop_dev(home: Path) -> None:
    backend = home / DEV_APP / "Contents/Resources/backend/attention-backend"
    if backend.exists() and dev_running(home / DEV):
        subprocess.run([str(backend), "stop", "--root-dir", str(home / DEV), "--wait"], check=True, timeout=60)
    quit_dev_window(home)
    for _ in range(50):
        if not dev_running(home / DEV):
            return
        time.sleep(0.2)
    raise RuntimeError("Attention Dev did not stop")


def start_dev(home: Path) -> None:
    if (home / "Library/LaunchAgents" / f"{DEV_LABEL}.plist").exists():
        subprocess.run(["/bin/launchctl", "kickstart", f"gui/{os.getuid()}/{DEV_LABEL}"], check=False, timeout=30)
    if (home / DEV_APP).exists():
        subprocess.run(["/usr/bin/open", str(home / DEV_APP)], check=False, timeout=30)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--no-start", action="store_true", help="Leave Attention Dev stopped afterwards")
    args = parser.parse_args()
    home = Path.home()
    stop_dev(home)
    result = copy_stable_to_dev(home)
    print(f"Copied the stable data into {result['dev']}: {result['items']} items, "
          f"{result['paths_rewritten']} stored paths repointed.")
    if result["previous_dev_data"]:
        print(f"Dev's previous data is in the Trash: {result['previous_dev_data']}")
    if not args.no_start:
        start_dev(home)
        print("Attention Dev started. Stop it fully when done (see RELEASING.md).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
