"""Synthetic PTY and loopback lifecycle checks; no real model or user install."""
import asyncio
import json
import subprocess
import sys
import pytest
from fastapi.testclient import TestClient
from attention.api.routes import create_app
from attention.contracts import ActorContext,RuntimeSettings
from attention.daemon import build_host
from attention.lifecycle import stopped
from test_secretary_terminal import office,tick,wait_for,screen,SECRETARY


def test_stop_work_closes_owned_claude_not_external_and_preserves_view(office):
    host,clock=office
    tick(host);assert wait_for(lambda:'READY' in screen(host),host)
    external=subprocess.Popen([sys.executable,'-c','import signal;signal.pause()'],start_new_session=True)
    app=create_app(host,host.artifacts.paths,RuntimeSettings());origin='http://127.0.0.1:8765';app.state.auth.bind_origin(origin)
    headers={'Authorization':'Bearer '+app.state.auth.ui_token,'Origin':origin}
    try:
        with TestClient(app,base_url=origin) as client:
            assert client.post('/v1/control',json={'action':'stop_work'}).status_code==401
            result=client.post('/v1/control',headers=headers,json={'action':'stop_work'})
            assert result.status_code==200 and result.json()['work_stopped'] is True
            assert external.poll() is None and not any(t.alive() for t in host.terminals.terminals.values())
            assert stopped(host)
            tick(host);assert not any(t.alive() for t in host.terminals.terminals.values())
            view=client.get('/v1/status',headers=headers).json()
            assert view['service']['work_stopped'] is True
            assert client.post('/v1/control',headers=headers,json={'action':'start_work'}).status_code==200
            assert not stopped(host)
    finally:external.terminate();external.wait(timeout=15)


def test_stop_failure_keeps_intent_and_does_not_signal_shutdown(case,monkeypatch):
    host=build_host(case.paths,RuntimeSettings());app=create_app(host,case.paths,RuntimeSettings())
    origin='http://127.0.0.1:8765';app.state.auth.bind_origin(origin);app.state.shutdown=asyncio.Event()
    headers={'Authorization':'Bearer '+app.state.auth.ui_token,'Origin':origin}
    async def denied():raise PermissionError('not stopped')
    monkeypatch.setattr(host.supervisor,'stop_all',denied)
    try:
        with TestClient(app,base_url=origin) as client:
            assert client.post('/v1/control',headers=headers,json={'action':'stop'}).status_code==409
            assert stopped(host) and not app.state.shutdown.is_set()
            state=client.get('/v1/status',headers=headers).json()['service']
            assert state['work_stopped'] is True and state['stop_confirmed'] is False
    finally:host.store.close()


def test_unstopped_terminal_retains_process_and_does_not_fake_finish(case,monkeypatch):
    from types import SimpleNamespace
    host=build_host(case.paths,RuntimeSettings())
    class Unstoppable:
        pid=12345
        def wait(self,timeout):raise subprocess.TimeoutExpired('synthetic',timeout)
    terminal=SimpleNamespace(key='synthetic',process=Unstoppable())
    host.terminals.terminals['synthetic']=terminal
    monkeypatch.setattr('attention.agents.terminals.os.killpg',lambda *args:None)
    monkeypatch.setattr('attention.agents.terminals.os.getpgid',lambda pid:pid)
    monkeypatch.setattr(host.terminals,'_wait_reading',lambda t,timeout:t.process.wait(timeout))  # the synthetic process never exits
    monkeypatch.setattr(host.terminals,'_finish',lambda *args:pytest.fail('Unstopped process falsely finished'))
    try:
        with pytest.raises(PermissionError):host.terminals.close_now()
        assert terminal.process is not None
    finally:host.terminals.terminals.clear();host.store.close()


def test_confirmed_shutdown_stops_actual_synthetic_service(case):
    from test_service_lifecycle import start_service,end_service
    daemon,process,data=start_service(case)
    try:
        assert daemon.stop_confirmed(case.paths,timeout=30)["confirmed"] is True
        process.communicate(timeout=15)
        assert process.poll() is not None
        assert daemon.stop_confirmed(case.paths)["confirmed"] is True
    finally:
        if process.poll() is None:end_service(daemon,process,case.paths)


def test_stop_intent_survives_rebuild_and_is_not_backed_up(case):
    host=build_host(case.paths,RuntimeSettings())
    from attention.lifecycle import stop_work
    asyncio.run(stop_work(host));host.store.close()
    again=build_host(case.paths,RuntimeSettings())
    try:assert stopped(again) and asyncio.run(again.tick())['waiting']=='user_stopped'
    finally:again.store.close()


def test_a_host_that_already_exited_counts_as_stopped(case):
    """The updater stops the old Host before replacing the app. If that Host already exited and left its endpoint
    behind, there is nothing to stop: confirm it instead of failing the update."""
    from attention import daemon
    runtime = case.paths.root_dir.resolve() / "runtime"
    runtime.mkdir(parents=True, mode=0o700)
    daemon._atomic_json(runtime / "endpoint.json", {"origin": "http://127.0.0.1:9", "boot_id": "gone",
                                                    "ui_capability": "x" * 40, "pid": 999999,
                                                    "process_identity": "darwin:0:0:0"})
    assert daemon.stop_confirmed(case.paths)["confirmed"] is True


def _installer_transaction(root, phase, when):
    import os
    file = root / "installer-transaction.json"
    file.write_text(json.dumps({"format": 2, "phase": phase}))
    os.utime(file, (when, when))


@pytest.mark.parametrize("phase", ["starting", "complete"])
def test_work_the_update_paused_resumes_when_the_new_version_starts(case, phase):
    """Review 2026-12-08: after updating from the app the old window stayed open, so nothing resumed the work and the
    window showed 工作已暂停. The new backend resumes it itself when an update finished after the stop."""
    from datetime import datetime
    from attention.lifecycle import resume_after_update, stop_state, stop_work
    host = build_host(case.paths, RuntimeSettings())
    asyncio.run(stop_work(host))
    stopped_at = datetime.fromisoformat(stop_state(host)["at"]).timestamp()
    _installer_transaction(case.paths.root_dir, phase, stopped_at + 30)
    try:
        assert resume_after_update(host, case.paths.root_dir) is True
        assert not stopped(host)
    finally:
        host.store.close()


@pytest.mark.parametrize("situation", ["no_update", "update_before_the_stop", "update_still_copying"])
def test_a_stop_the_user_made_stays_stopped(case, situation):
    from datetime import datetime
    from attention.lifecycle import resume_after_update, stop_state, stop_work
    host = build_host(case.paths, RuntimeSettings())
    asyncio.run(stop_work(host))
    stopped_at = datetime.fromisoformat(stop_state(host)["at"]).timestamp()
    if situation == "update_before_the_stop":
        _installer_transaction(case.paths.root_dir, "complete", stopped_at - 3600)
    elif situation == "update_still_copying":
        _installer_transaction(case.paths.root_dir, "copied", stopped_at + 30)
    try:
        assert resume_after_update(host, case.paths.root_dir) is False
        assert stopped(host)
    finally:
        host.store.close()


def test_stopping_does_not_wait_on_the_windows_open_streams():
    """2026-12-09: with the secretary's page open, its terminal stream (up to 25 s, then reopened) kept the service
    from exiting within stop --wait's 20 s. The service gives open requests a few seconds, then exits."""
    from pathlib import Path
    daemon = (Path(__file__).resolve().parents[1] / "src/attention/daemon.py").read_text()
    config = daemon.split("server = uvicorn.Server(uvicorn.Config(", 1)[1].split("\n", 1)[0]
    limit = int(config.split("timeout_graceful_shutdown=", 1)[1].split(")", 1)[0])
    assert 0 < limit < 20
