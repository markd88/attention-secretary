"""scripts/copy_stable_to_dev.py gives Attention Dev a copy of the real data without ever touching the stable copy."""
import fcntl
import hashlib
import json
import sqlite3
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from copy_stable_to_dev import copy_stable_to_dev  # noqa: E402


def make_stable(home: Path) -> Path:
    stable = home / ".attention"
    (stable / "runtime").mkdir(parents=True)
    db = sqlite3.connect(stable / "runtime/runtime.sqlite3")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE runs (id TEXT, cwd TEXT, body_json TEXT, n INTEGER)")
    db.execute("INSERT INTO runs VALUES ('r1', ?, ?, 3)",
               (str(stable / "workspaces/executions/a"), json.dumps({"root": str(stable), "other": "/elsewhere/.attention/x"})))
    db.execute("INSERT INTO runs VALUES ('r2', '/Users/someone/project', '{}', 4)")
    db.execute("CREATE VIRTUAL TABLE search USING fts5(body)")
    db.execute("INSERT INTO search VALUES ('hello')")
    db.commit(); db.close()
    for name, text in [("secretary/persona.md", "be brief"), ("artifacts/a.md", "result"),
                       ("workspaces/executions/a/note.txt", "x"), ("cli/sessions/s/settings.json", "{}"),
                       ("backups/old.sqlite3", "old"), ("runtime/endpoint.json", "{}")]:
        path = stable / name; path.parent.mkdir(parents=True, exist_ok=True); path.write_text(text)
    return stable


def digest(folder: Path) -> dict:
    return {str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob("*")) if p.is_file() and not p.name.endswith("-shm")}


def test_dev_gets_the_records_settings_and_results_pointing_at_its_own_folder(tmp_path):
    stable = make_stable(tmp_path)
    copy_stable_to_dev(tmp_path, trash=tmp_path / "Trash")
    dev = tmp_path / ".attention-dev"
    db = sqlite3.connect(dev / "runtime/runtime.sqlite3")
    rows = dict((r[0], r[1:]) for r in db.execute("SELECT id,cwd,body_json,n FROM runs"))
    assert rows["r1"][0] == str(dev / "workspaces/executions/a")
    assert json.loads(rows["r1"][1]) == {"root": str(dev), "other": "/elsewhere/.attention/x"}
    assert rows["r1"][2] == 3 and rows["r2"] == ("/Users/someone/project", "{}", 4)
    assert db.execute("SELECT body FROM search").fetchone() == ("hello",)
    assert (dev / "secretary/persona.md").read_text() == "be brief"
    assert (dev / "artifacts/a.md").read_text() == "result"
    assert (dev / "workspaces/executions/a/note.txt").exists()
    # Per-run state and the stable app's own backups stay behind; the Dev backend makes its own.
    assert not (dev / "cli").exists() and not (dev / "backups").exists()
    assert not (dev / "runtime/endpoint.json").exists()
    assert (dev.stat().st_mode & 0o777) == 0o700 and (dev / "runtime").stat().st_mode & 0o777 == 0o700
    assert str(stable) + "/" not in "".join(map(str, db.execute("SELECT cwd||body_json FROM runs").fetchall()))


def test_the_stable_folder_is_not_changed(tmp_path):
    stable = make_stable(tmp_path)
    before = digest(stable)
    copy_stable_to_dev(tmp_path, trash=tmp_path / "Trash")
    assert digest(stable) == before


def test_old_dev_data_goes_to_the_trash_not_deleted(tmp_path):
    make_stable(tmp_path)
    old = tmp_path / ".attention-dev"; (old / "runtime").mkdir(parents=True); (old / "mine.txt").write_text("keep")
    result = copy_stable_to_dev(tmp_path, trash=tmp_path / "Trash")
    moved = Path(result["previous_dev_data"])
    assert moved.parent == tmp_path / "Trash" and (moved / "mine.txt").read_text() == "keep"


def test_refuses_while_dev_is_running(tmp_path):
    make_stable(tmp_path)
    runtime = tmp_path / ".attention-dev/runtime"; runtime.mkdir(parents=True)
    lock = (runtime / "service.lock").open("a+")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        with pytest.raises(RuntimeError, match="Dev is running"):
            copy_stable_to_dev(tmp_path, trash=tmp_path / "Trash")
    finally:
        lock.close()
    assert (runtime / "service.lock").exists()   # nothing moved


def test_refuses_without_stable_data(tmp_path):
    with pytest.raises(RuntimeError, match="No stable data"):
        copy_stable_to_dev(tmp_path, trash=tmp_path / "Trash")
    assert not (tmp_path / ".attention-dev").exists()


def test_a_dev_window_that_will_not_quit_is_terminated(tmp_path):
    """Seen 2026-12-07: quitting Attention Dev through AppleScript hung and then said "User canceled"."""
    import subprocess
    from copy_stable_to_dev import quit_dev_window
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        if argv[0] == "/usr/bin/osascript":
            raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))
        return subprocess.CompletedProcess(argv, 0)
    quit_dev_window(tmp_path, run=run)
    assert calls[-1] == ["/usr/bin/pkill", "-TERM", "-f", "^" + str(tmp_path / "Applications/Attention Dev.app/Contents/MacOS/Attention").replace(".", "\\.") + "$"]
    assert all("/Applications/Attention.app" not in " ".join(argv) for argv in calls)   # never the stable app
