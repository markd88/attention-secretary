"""A CLI that is on PATH but fails to run counts as unavailable, the same as a missing one."""
import subprocess
import sys

from attention.agents import tool_health


def script(path, body):
    path.write_text("#!" + sys.executable + " -I\n" + body)
    path.chmod(0o700)
    return path


def setup_function():
    tool_health.forget()


def test_working_cli_runs(tmp_path):
    assert tool_health.runs(script(tmp_path / "claude", "print('2.1.0 (Claude Code)')"))


def test_broken_cli_does_not_run(tmp_path):
    assert not tool_health.runs(script(tmp_path / "claude", "import sys; sys.stderr.write('Error: Cannot find module'); sys.exit(1)"))


def test_cli_that_prints_no_version_does_not_run(tmp_path):
    assert not tool_health.runs(script(tmp_path / "claude", "print('hello')"))


def test_missing_cli_does_not_run(tmp_path):
    assert not tool_health.runs(tmp_path / "nothing")
    assert not tool_health.runs(None)


def test_hanging_cli_does_not_run(tmp_path):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 15)
    assert not tool_health.runs(script(tmp_path / "claude", "print('1.0')"), run=timeout)


def test_result_is_cached_and_a_fix_shows_up(tmp_path):
    cli = script(tmp_path / "claude", "print('1.0')")
    calls, clock = [], [0.0]

    def run(*args, **kwargs):
        calls.append(1)
        return subprocess.CompletedProcess(args[0], 1 if len(calls) == 1 else 0, "", "")
    assert not tool_health.runs(cli, run=run, now=lambda: clock[0])
    assert not tool_health.runs(cli, run=run, now=lambda: clock[0])
    assert len(calls) == 1                                  # polled again without starting the CLI
    clock[0] += tool_health.BROKEN_FOR + 1
    run_ok = lambda *a, **k: (calls.append(1), subprocess.CompletedProcess(a[0], 0, "2.0.1", ""))[1]
    assert tool_health.runs(cli, run=run_ok, now=lambda: clock[0])   # fixed: seen soon after


def test_reinstalled_cli_is_checked_again(tmp_path):
    cli = script(tmp_path / "claude", "import sys; sys.exit(1)")
    assert not tool_health.runs(cli)
    script(cli, "print('2.1.0')" + " " * 10)                # a new file (size/mtime change) skips the cache
    assert tool_health.runs(cli)
