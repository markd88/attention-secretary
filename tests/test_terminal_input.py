from pathlib import Path
import shutil
import subprocess
import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_terminal_writer_refuses_to_acknowledge_partial_pty_write(monkeypatch):
    from types import SimpleNamespace
    import attention.agents.terminals as module
    from attention.contracts import ActorContext
    calls=[]
    terminal=SimpleNamespace(host_delivery_id=None,master=1,last_user_input=0,last_activity=0,awaiting_trust=False)
    manager=SimpleNamespace(get=lambda key:terminal)
    def partial(master,data):
        calls.append(bytes(data))
        if len(calls)==1:return 2
        raise OSError("closed")
    monkeypatch.setattr(module.os,"write",partial)
    with pytest.raises(ValueError,match="unknown"):
        module.TerminalManager.write(manager,ActorContext(kind="user",actor_id="ui"),"a",b"hello")
    assert calls==[b"hello",b"llo"]


def test_partial_pty_write_completes_remaining_bytes_without_replaying_prefix(monkeypatch):
    from types import SimpleNamespace
    import attention.agents.terminals as module
    from attention.contracts import ActorContext
    calls=[]
    terminal=SimpleNamespace(host_delivery_id=None,master=1,last_user_input=0,last_activity=0,awaiting_trust=False)
    manager=SimpleNamespace(get=lambda key:terminal)
    def partial(master,data):
        calls.append(bytes(data))
        return min(2,len(data))
    monkeypatch.setattr(module.os,"write",partial)
    module.TerminalManager.write(manager,ActorContext(kind="user",actor_id="ui"),"a",b"hello")
    assert calls==[b"hello",b"llo",b"o"]


def test_actual_terminal_input_queue_scopes_serializes_and_never_auto_replays():
    if not shutil.which("node"):
        pytest.skip("node is required")
    result = subprocess.run(["node", str(ROOT / "tests/js/terminal_input_harness.js"),
                             str(ROOT / "src/attention/resources/web/secretary.js")], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert "no automatic replay" in result.stdout


def test_the_secretary_window_rejoins_the_reopened_session_instead_of_ending():
    if not shutil.which("node"):
        pytest.skip("node is required")
    result = subprocess.run(["node", str(ROOT / "tests/js/terminal_reconnect_harness.js"),
                             str(ROOT / "src/attention/resources/web/secretary.js")], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert "rejoins the reopened session" in result.stdout


def test_the_window_drops_bare_mouse_moves_only():
    result = subprocess.run(["node", str(ROOT / "tests/js/terminal_mouse_harness.js"),
                             str(ROOT / "src/attention/resources/web/secretary.js")], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert "bare moves dropped" in result.stdout
