"""Spawn ownership is durable before stdout; restart does not release a live orphan."""
import asyncio
import json
import os
import subprocess
import sys

from conftest import component
from test_supervisor import build


def test_reconcile_terminates_unresponsive_owned_orphan_before_release(case, store):
    from attention.runtime.supervisor import process_identity
    unit = build(case, store)
    unit.supervisor.quota.reserve(unit.request)
    process = subprocess.Popen([sys.executable, "-I", "-c", "import signal,time; signal.signal(signal.SIGINT,signal.SIG_IGN); signal.signal(signal.SIGTERM,signal.SIG_IGN); print('ready',flush=True); time.sleep(30)"], start_new_session=True, stdout=subprocess.PIPE)
    assert process.stdout.readline() == b"ready\n"
    with store.transaction() as connection:
        connection.execute("UPDATE runs SET state='running',pid=?,pgid=?,process_identity=? WHERE run_id='run1'",(process.pid,process.pid,process_identity(process.pid)))
    try:
        asyncio.run(unit.supervisor.reconcile())
        process.poll()
        assert process.returncode is not None
        with store.transaction() as connection:
            assert connection.execute("SELECT released_at FROM quota_reservations WHERE run_id='run1'").fetchone()[0] is not None
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)


def test_cli_registers_spawn_before_task_input_or_first_output(case, store):
    module = component("attention.runtime.processes")
    registry = module.ProcessRegistry(store)
    process = subprocess.Popen([sys.executable,"-I","-c","import time; time.sleep(30)"],start_new_session=True)
    try:
        registry.register("run1", "cli", process.pid)
        with store.transaction() as connection:
            rows = connection.execute("SELECT value_json FROM settings WHERE key LIKE 'owned_process:%'").fetchall()
        assert json.loads(rows[0][0])["pid"] == process.pid
        assert json.loads(rows[0][0])["process_identity"]
    finally:
        asyncio.run(registry.stop_run("run1"))
        process.wait(timeout=5)


def test_command_ownership_is_reconciled_independently_of_cli(case, store):
    registry = component("attention.runtime.processes").ProcessRegistry(store)
    unit = build(case, store)
    unit.supervisor.quota.reserve(unit.request)
    process = subprocess.Popen([sys.executable,"-I","-c","import time; time.sleep(30)"],start_new_session=True)
    registry.register("run1","command",process.pid)
    try:
        asyncio.run(unit.supervisor.reconcile())
        process.poll()
        assert process.returncode is not None
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
