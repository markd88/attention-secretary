"""The app's tiny hook program (native/hook) keeps the Python hook's contract, and neither lets a stuck lock or a
missing report hold a finished turn up."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from types import SimpleNamespace

import pytest

from attention.agents import terminal_hook
from attention.agents.terminals import HOOK_TIMEOUT, _final_answer_before, _hook_config, _hook_script, _pending_note

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def program(tmp_path_factory):
    if not shutil.which("xcrun"):
        pytest.skip("needs the Xcode command line tools")
    out = tmp_path_factory.mktemp("hook") / "attention-hook"
    subprocess.run(["xcrun", "swiftc", "-O", str(ROOT / "native/hook/main.swift"), "-o", str(out)], check=True,
                   capture_output=True)
    return out


@pytest.fixture(params=["program", "python"])
def run_hook(request, tmp_path):
    """Both implementations, called the way Claude calls them: JSON on stdin, the note's output on stdout."""
    if request.param == "program":
        binary = request.getfixturevalue("program")
        command = lambda hook_file: [str(binary), str(hook_file)]
    else:
        import threading
        scripts, guard = {}, threading.Lock()
        def command(hook_file):   # written once: rewriting it while another thread runs it gives "Exec format error"
            with guard:
                if hook_file not in scripts:
                    scripts[hook_file] = _hook_script(hook_file)
            return [str(scripts[hook_file])]
    def run(hook_file, payload, timeout=20):
        return subprocess.run(command(hook_file), input=json.dumps(payload, ensure_ascii=False), capture_output=True,
                              text=True, timeout=timeout).stdout
    return run


def lines(hook_file):
    return [json.loads(line) for line in hook_file.read_text().splitlines()]


def test_the_note_goes_only_to_the_line_the_host_typed_and_only_once(tmp_path, run_hook):
    hook_file = tmp_path / "stop-r1.jsonl"
    _pending_note(SimpleNamespace(hook_file=hook_file), "⏰ 10:30 例行检查", "来自 Attention 的说明")
    assert run_hook(hook_file, {"hook_event_name": "UserPromptSubmit", "prompt": "帮我看看今天的事"}) == ""
    out = run_hook(hook_file, {"hook_event_name": "UserPromptSubmit", "prompt": " ⏰ 10:30\n例行检查 ",
                               "attention_host_prompt": False})
    assert json.loads(out)["hookSpecificOutput"]["additionalContext"] == "来自 Attention 的说明"
    assert run_hook(hook_file, {"hook_event_name": "UserPromptSubmit", "prompt": "⏰ 10:30 例行检查"}) == ""
    first, second, third = lines(hook_file)
    assert "attention_delivery_id" not in first and second["attention_host_prompt"] is True
    assert isinstance(second["attention_delivery_id"], str) and "attention_host_prompt" not in third
    assert not hook_file.with_suffix(".pending.json").exists()


def test_a_callers_own_receipt_fields_are_dropped(tmp_path, run_hook):
    hook_file = tmp_path / "stop-r1.jsonl"
    run_hook(hook_file, {"hook_event_name": "Stop", "attention_delivery_id": "forged", "attention_host_prompt": True})
    assert lines(hook_file) == [{"hook_event_name": "Stop"}]


def test_an_expired_note_is_removed_and_another_sessions_note_is_kept(tmp_path, run_hook):
    hook_file = tmp_path / "stop-r1.jsonl"
    _pending_note(SimpleNamespace(hook_file=hook_file, session_id="s-1"), "host-line", "x")
    note = hook_file.with_suffix(".pending.json")
    body = json.loads(note.read_text())
    body["session_id"] = "s-1"; note.write_text(json.dumps(body)); note.chmod(0o600)
    assert run_hook(hook_file, {"hook_event_name": "UserPromptSubmit", "prompt": "host-line", "session_id": "s-2"}) == ""
    assert note.exists()
    body["expires_at"] = time.time() - 1; note.write_text(json.dumps(body)); note.chmod(0o600)
    assert run_hook(hook_file, {"hook_event_name": "UserPromptSubmit", "prompt": "host-line", "session_id": "s-1"}) == ""
    assert not note.exists()


def test_concurrent_prompts_consume_the_note_once(tmp_path, run_hook):
    hook_file = tmp_path / "stop-r1.jsonl"
    _pending_note(SimpleNamespace(hook_file=hook_file), "host-line", "once")
    with ThreadPoolExecutor(max_workers=4) as pool:
        outputs = list(pool.map(lambda _: run_hook(hook_file, {"hook_event_name": "UserPromptSubmit", "prompt": "host-line"}),
                                range(4)))
    assert sum(bool(out) for out in outputs) == 1 and len(lines(hook_file)) == 4


def test_a_stuck_lock_never_holds_a_turn_up(tmp_path, run_hook):
    """A turn ending is written at once; a prompt waits a few seconds at most, then is logged without the note."""
    hook_file = tmp_path / "stop-r1.jsonl"
    _pending_note(SimpleNamespace(hook_file=hook_file), "host-line", "x")
    holder = os.open(hook_file.with_suffix(".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        started = time.monotonic()
        run_hook(hook_file, {"hook_event_name": "Stop", "session_id": "s"})
        assert time.monotonic() - started < 3
        started = time.monotonic()
        assert run_hook(hook_file, {"hook_event_name": "UserPromptSubmit", "prompt": "host-line"}) == ""
        assert time.monotonic() - started < terminal_hook.LOCK_WAIT + 5
    finally:
        os.close(holder)
    assert [line["hook_event_name"] for line in lines(hook_file)] == ["Stop", "UserPromptSubmit"]


def test_the_program_is_fast(tmp_path, program):
    hook_file = tmp_path / "stop-r1.jsonl"
    started = time.monotonic()
    for _ in range(10):
        subprocess.run([str(program), str(hook_file)], input='{"hook_event_name": "Stop"}', text=True, check=True)
    assert (time.monotonic() - started) / 10 < 0.3


def test_claude_gives_up_on_a_hook_after_thirty_seconds(tmp_path):
    config = _hook_config(tmp_path / "stop-r1.jsonl")
    assert config[0]["hooks"][0]["timeout"] == HOOK_TIMEOUT == 30


def test_the_packaged_app_runs_its_hook_program(tmp_path, monkeypatch):
    contents = tmp_path / "Attention.app/Contents"
    backend = contents / "Resources/backend/attention-backend"
    helper = contents / "MacOS/attention-hook"
    for path in (backend, helper):
        path.parent.mkdir(parents=True, exist_ok=True); path.write_text("#!/bin/sh\n"); path.chmod(0o700)
    monkeypatch.setattr("sys.frozen", True, raising=False)
    monkeypatch.setattr("sys.executable", str(backend))
    script = _hook_script(tmp_path / "stop-r1.jsonl").read_text()
    assert str(helper.resolve()) in script and "terminal-hook" not in script
    helper.unlink()   # an app without it still works, through the backend
    assert "terminal-hook" in _hook_script(tmp_path / "stop-r2.jsonl").read_text()


def entry(kind, stop_reason=None, seconds_ago=0):
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - seconds_ago))
    body = {"type": kind, "timestamp": stamp}
    if kind == "assistant":
        body["message"] = {"stop_reason": stop_reason}
    return json.dumps(body)


# (kind, stop_reason, seconds_ago) per entry; the timestamps are made when the test runs, not when the tests are
# collected (on a slow CI Mac minutes pass in between, and "10 seconds ago" becomes old).
@pytest.mark.parametrize("record,ended", [
    ([("user", None, 300), ("assistant", "end_turn", 200), ("system", None, 199)], True),
    ([("assistant", "end_turn", 10)], False),                                  # too recent: maybe still finishing
    ([("assistant", "tool_use", 200)], False),                                 # a tool call is still running
    ([("assistant", "end_turn", 300), ("user", None, 200)], False),            # a newer message came in
])
def test_claudes_own_record_says_when_a_turn_is_over(tmp_path, record, ended):
    transcript = tmp_path / "s.jsonl"
    transcript.write_text("\n".join(entry(kind, reason, ago) for kind, reason, ago in record) + "\n")
    assert _final_answer_before(transcript, time.time() - 90) is ended
