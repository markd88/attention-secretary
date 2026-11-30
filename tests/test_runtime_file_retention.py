"""Remove only disposable runtime temp files; recovery evidence stays."""
from factories import seed
import asyncio
from datetime import timedelta
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from attention.contracts import RuntimeSettings
from attention.daemon import build_host, step
from attention.runtime.file_retention import RuntimeFileRetention
from attention.runtime.store import encode


def private(path: Path, body="{}"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o600)
    return path


@pytest.fixture
def host(case):
    value = seed(build_host(case.paths, RuntimeSettings()))
    value.clock = value.store.clock = case.clock
    value.runtime_files.clock = case.clock
    yield value
    value.store.close()


def run_row(db, run_id, state):
    db.execute(
        "INSERT INTO runs(run_id,goal_id,role,worker_id,grant_id,fence,state) VALUES (?,?,?,'worker',?,?,?)",
        (run_id, "goal-" + run_id, "worker", "grant-" + run_id, 1, state),
    )


def session_home(root: Path, name="fixture-home"):
    home = root / "runtime" / "cli" / "sessions" / name
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    return home


def context_files(root: Path, run_id: str):
    key = hashlib.sha256(run_id.encode()).hexdigest()
    directory = root / "runtime" / "cli" / "contexts"
    return (
        private(directory / f"{key}-context.json"),
        private(directory / f"{key}-mcp.json"),
    )


def interactive_files(root: Path, run_id: str):
    directory = root / "runtime" / "interactive"
    return (
        private(directory / f"{run_id}.json"),
        private(directory / f"{run_id}.command", "#!/bin/sh\n"),
    )


def hook_files(home: Path, run_id: str):
    hook = private(home / f"stop-{run_id}.jsonl", '{"hook_event_name":"Stop"}\n')
    script = private(home / f"stop-{run_id}.sh", "#!/bin/sh\n")
    pending = private(home / f"stop-{run_id}.pending.json")
    lock = private(home / f"stop-{run_id}.lock")
    return hook, script, pending, lock


def user_terminal_files(root: Path, key: str):
    directory = root / "runtime" / "terminals"
    settings = private(directory / f"settings-{key}.json")
    hook = private(directory / f"stop-{key}.jsonl", '{"hook_event_name":"Stop"}\n')
    script = private(directory / f"stop-{key}.sh", "#!/bin/sh\n")
    pending = private(directory / f"stop-{key}.pending.json")
    lock = private(directory / f"stop-{key}.lock")
    return settings, hook, script, pending, lock


def test_cleanup_removes_only_finished_execution_temp_files(host, case):
    root = case.paths.root_dir
    with host.store.transaction() as db:
        run_row(db, "done", "succeeded")
    context = context_files(root, "done")
    interactive = interactive_files(root, "done")
    home = session_home(root)
    hook, script, pending, lock = hook_files(home, "done")
    run_settings = private(home / "run-settings.json")
    prompt = private(home / "secretary-prompt.md", "prompt")
    usage = private(home / "usage.json", '{"session_id":"keep"}')
    transcript = private(home / ".claude" / "projects" / "fixture" / "session.jsonl", '{"type":"summary"}\n')
    reporting = root / "runtime" / "reporting" / "execution-1"
    reporter = private(reporting / "reporter.json")
    outbox = reporting / "reporter.outbox.sqlite3"
    outbox.write_bytes(b"sqlite")
    outbox.chmod(0o600)

    assert host.runtime_files.cleanup() == 8
    for path in (*context, *interactive, hook, script, pending, lock):
        assert not path.exists()
    for path in (run_settings, prompt, usage, transcript, reporter, outbox):
        assert path.exists()


def test_cleanup_removes_closed_user_session_helper_files(host, case):
    root = case.paths.root_dir
    settings, hook, script, pending, lock = user_terminal_files(root, "linked")
    assert host.runtime_files.cleanup() == 5
    for path in (settings, hook, script, pending, lock):
        assert not path.exists()


def test_cleanup_preserves_active_user_session_helper_files(host, case):
    root = case.paths.root_dir
    files = user_terminal_files(root, "linked")
    active = SimpleNamespace(key="linked", request=None, process=object(), hook_file=files[1])
    assert host.runtime_files.cleanup([active]) == 0
    for path in files:
        assert path.exists()


def test_cleanup_preserves_active_or_recovery_bound_temp_files(host, case):
    root = case.paths.root_dir
    with host.store.transaction() as db:
        run_row(db, "active", "running")
        db.execute(
            "INSERT INTO session_leases(session_key,owner,expires_at) VALUES ('terminal:active',?,?)",
            ("active", (case.clock.now() + timedelta(hours=1)).isoformat()),
        )
        db.execute(
            "INSERT INTO settings VALUES (?,?)",
            (
                "interactive:fixture",
                encode(
                    {
                        "request": {"run_id": "active", "goal_id": "goal-active", "role": "worker", "worker_id": "worker",
                                     "cwd": str(root), "grant_id": "grant-active", "fence": 1, "input_event_ids": [],
                                     "purpose": "Interactive", "profile_id": "fixture", "session_id": "session"},
                        "actor": {"kind": "user", "actor_id": "ui"},
                        "expires_at": (case.clock.now() + timedelta(minutes=5)).isoformat(),
                        "started": False,
                    }
                ),
            ),
        )
    context = context_files(root, "active")
    interactive = interactive_files(root, "active")
    home = session_home(root, "protected-home")
    hook, script, pending, lock = hook_files(home, "active")
    with host.store.transaction() as db:
        db.execute(
            "INSERT INTO settings VALUES (?,?)",
            ("terminal_delivery:active", encode({"run_id": "active", "hook_file": str(hook), "phase": "sending"})),
        )

    assert host.runtime_files.cleanup() == 0
    for path in (*context, *interactive, hook, script, pending, lock):
        assert path.exists()


def test_tick_and_offline_step_maintain_runtime_temp_files_but_explicit_stop_does_not(host, case, monkeypatch):
    root = case.paths.root_dir
    with host.store.transaction() as db:
        run_row(db, "old", "failed")
        db.execute("UPDATE inbox_events SET state='processed'")
    context = context_files(root, "old")
    interactive = interactive_files(root, "old")
    home = session_home(root, "maintained-home")
    hook, script, pending, lock = hook_files(home, "old")
    calls = []

    async def advance(events):
        calls.append(events)
        return {"started": []}

    monkeypatch.setattr(host, "_advance", advance)
    assert asyncio.run(host.tick()) == {"started": []}
    assert len(calls) == 1
    for path in (*context, *interactive, hook, script, pending, lock):
        assert not path.exists()

    context = context_files(root, "stopped")
    with host.store.transaction() as db:
        run_row(db, "stopped", "failed")
        db.execute("INSERT INTO settings VALUES ('background_user_stopped',?)", (encode({"stopped": True}),))
    app = SimpleNamespace(state=SimpleNamespace(model_execution_enabled=False))
    case.clock.advance(61)
    asyncio.run(step(host, app))
    assert context[0].exists() and context[1].exists()


def test_maintenance_failure_rolls_back_and_retries(host, case):
    root = case.paths.root_dir
    with host.store.transaction() as db:
        run_row(db, "one", "failed")
        run_row(db, "two", "failed")
    directory = root / "runtime" / "cli" / "contexts"
    one = private(directory / (hashlib.sha256(b"one").hexdigest() + "-context.json"))
    two = private(directory / (hashlib.sha256(b"two").hexdigest() + "-context.json"))
    original = RuntimeFileRetention._delete

    def fail_once(path):
        if path == two:
            raise OSError("synthetic cleanup failure")
        return original(path)

    host.runtime_files._delete = fail_once
    assert host.runtime_files.maintain() == 0
    assert two.exists()
    host.runtime_files._delete = original
    case.clock.advance(61)
    assert host.runtime_files.maintain() >= 1
    assert not two.exists()
