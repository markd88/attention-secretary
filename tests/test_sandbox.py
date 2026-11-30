"""Real local sandbox tests: permitted code works, file/network escape does not."""
import asyncio
import os
import socket
import sys

from conftest import component


def backend():
    return component("attention.workspaces.sandbox").MacSandbox()


def run(sandbox, workspace, code):
    return asyncio.run(sandbox.execute([sys.executable, "-I", "-c", code], workspace, 10))


def test_allowed_stdlib_execution_inside_workspace(tmp_path):
    workspace = tmp_path / "work"
    workspace.mkdir()
    result = run(backend(), workspace, "from pathlib import Path; Path('result').write_text('safe'); print('safe')")
    assert result["returncode"] == 0, result
    assert (workspace / "result").read_text() == "safe"


def test_command_cannot_read_control_or_credentials(tmp_path):
    workspace = tmp_path / "work"
    workspace.mkdir()
    secret = tmp_path / "fake-control-secret"
    secret.write_text("fixture secret")
    result = run(backend(), workspace, f"from pathlib import Path; print(Path({str(secret)!r}).read_text())")
    assert result["returncode"] != 0
    assert "fixture secret" not in result["stdout"]


def test_command_cannot_write_outside_workspace(tmp_path):
    workspace = tmp_path / "work"
    workspace.mkdir()
    outside = tmp_path / "outside"
    result = run(backend(), workspace, f"from pathlib import Path; Path({str(outside)!r}).write_text('escape')")
    assert result["returncode"] != 0
    assert not outside.exists()


def test_network_write_denied(tmp_path):
    workspace = tmp_path / "work"
    workspace.mkdir()
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    try:
        result = run(backend(), workspace, f"import socket; s=socket.create_connection(('127.0.0.1',{port}),timeout=1); s.sendall(b'test')")
        assert result["returncode"] != 0
    finally:
        listener.close()


def test_command_env_excludes_connection_secrets(tmp_path, monkeypatch):
    workspace = tmp_path / "work"
    workspace.mkdir()
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "do-not-inherit")
    result = run(backend(), workspace, "import os; print(os.environ.get('ANTHROPIC_AUTH_TOKEN','absent'))")
    assert result["returncode"] == 0, result
    assert result["stdout"].strip() == "absent"


def test_command_cannot_fork_an_untracked_process(tmp_path):
    workspace = tmp_path / "work"
    workspace.mkdir()
    result = run(backend(), workspace, "import os; pid=os.fork(); os._exit(0) if pid == 0 else os.waitpid(pid,0)")
    assert result["returncode"] != 0


def test_command_output_limit_is_enforced_while_streaming(tmp_path):
    workspace = tmp_path / "work"
    workspace.mkdir()
    result = run(backend(), workspace, "import sys; sys.stdout.write('x' * (2 * 1024 * 1024))")
    assert result["status"] == "output_limit"
    assert len(result["stdout"].encode()) <= 1048576
