"""Host messages to the secretary: the user sees one short line; the details and "this came from Attention" reach
Claude as hidden context through the UserPromptSubmit hook."""
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import time

import pytest
from types import SimpleNamespace

from attention.agents.terminals import _hook_script, _pending_note
from attention.goals.secretary import PERIODIC_PURPOSE, _event_message


def event(source, kind, payload):
    return SimpleNamespace(source=source, kind=kind, payload=payload, event_id="e-" + kind, goal_id=None)


def test_screen_line_is_short_and_the_note_carries_the_details():
    now = datetime(2026, 11, 23, 10, 30, tzinfo=timezone.utc)
    events = [event("timer", "timer.due", {"purpose": PERIODIC_PURPOSE}),
              event("agent", "execution.progress", {"execution_id": "x1", "report": {"kind": "result_ready", "summary": "结账页做完了，测试通过"}})]
    line, note = _event_message(events, now, title_of=lambda ident: "结账页")
    assert line == "⏰ 10:30 例行检查 · 📬 结账页有结果了"
    assert "Host" not in line and "read_input" not in line
    assert "不是用户本人发言" in note and "结账页做完了" in note and "例行检查完，没有需要你处理的" in note


def test_the_users_clicks_in_the_window_read_as_what_they_did():
    """User feedback 2026-12-09: marking an item done on Today showed as 「💬 新消息：Explicit item update from toda」."""
    now = datetime(2026, 12, 9, 10, 30, tzinfo=timezone.utc)
    title = {"t1": "向 DSO 提交离职报告"}.get
    said = lambda text: event("user", "user.message", {"text": text})
    cases = [
        ("Explicit item update from today's list: " + json.dumps({"item_id": "t1", "stage": "completed"}), "👆 你在首页标了做完了：向 DSO 提交离职报告"),
        ("Explicit item restore: " + json.dumps({"item_id": "t1"}), "👆 你移回了全部事项：向 DSO 提交离职报告"),
        ("Explicit item update: " + json.dumps({"item_id": "t1", "fields": {"stage": "completed"}}), "👆 你标了做完了：向 DSO 提交离职报告"),
        ("Explicit item update: " + json.dumps({"item_id": "t1", "fields": {"title": "x"}}), "👆 你改了：向 DSO 提交离职报告"),
        ("今天先做报销", "💬 新消息：今天先做报销"),
    ]
    for text, shown in cases:
        line, note = _event_message([said(text)], now, item_title=title)
        assert line == shown, text
        assert "Explicit" not in line
    # Reopened from Today's list: the mark that did it (还没做, 做了一部分, 今天不做) has its own line.
    line, _ = _event_message([said("Explicit item update from today's list: " + json.dumps({"item_id": "t1", "stage": "reopened"})),
                              event("user", "user.feedback", {"verdict": "undo", "text": "向 DSO 提交离职报告"})], now, item_title=title)
    assert line == "👆 你在首页撤销了标记：向 DSO 提交离职报告"


def hook(script, payload):
    return subprocess.run([str(script)], input=json.dumps(payload, ensure_ascii=False), capture_output=True, text=True).stdout


def test_hook_hands_claude_the_note_only_for_the_line_the_host_typed(tmp_path):
    hook_file = tmp_path / "stop-r1.jsonl"
    script = _hook_script(hook_file)
    terminal = SimpleNamespace(hook_file=hook_file)
    _pending_note(terminal, "⏰ 10:30 例行检查", "来自 Attention 的说明")
    typed_by_user = hook(script, {"hook_event_name": "UserPromptSubmit", "prompt": "帮我看看今天的事"})
    assert typed_by_user == ""                                   # the user's own words get no Host note
    out = hook(script, {"hook_event_name": "UserPromptSubmit", "prompt": "⏰ 10:30 例行检查"})
    assert json.loads(out)["hookSpecificOutput"]["additionalContext"] == "来自 Attention 的说明"
    assert hook(script, {"hook_event_name": "UserPromptSubmit", "prompt": "⏰ 10:30 例行检查"}) == ""   # used once
    lines = hook_file.read_text().splitlines()
    assert len(lines) == 3 and json.loads(lines[0])["prompt"] == "帮我看看今天的事"   # every event still reaches the Host


def test_english_screen_line_keeps_original_titles_and_hidden_context(monkeypatch):
    from attention import i18n
    monkeypatch.setattr(i18n, "_language", "en")
    now = datetime(2026, 11, 23, 10, 30, tzinfo=timezone.utc)
    events = [event("timer", "timer.due", {"purpose": PERIODIC_PURPOSE}),
              event("agent", "execution.progress", {"execution_id": "x1", "report": {"kind": "result_ready", "summary": "测试通过"}})]
    line, note = _event_message(events, now, title_of=lambda ident: "用户的项目")
    assert line == "⏰ 10:30 Routine check · 📬 用户的项目 has a result"
    assert "测试通过" not in line and "测试通过" in note and "不是用户本人发言" in note


@pytest.mark.parametrize("payload", [
    {"hook_event_name": "UserPromptSubmit", "prompt": "请解释 ⏰ 10:30 例行检查 的含义"},
    {"hook_event_name": "Stop", "prompt": "⏰ 10:30 例行检查"},
    {"hook_event_name": "Unknown", "prompt": "⏰ 10:30 例行检查"},
    {"hook_event_name": "UserPromptSubmit", "prompt": "other", "metadata": "⏰ 10:30 例行检查"},
])
def test_hook_does_not_consume_note_for_substrings_or_other_events(tmp_path, payload):
    hook_file = tmp_path / "stop-r1.jsonl"
    script = _hook_script(hook_file)
    _pending_note(SimpleNamespace(hook_file=hook_file), "⏰ 10:30 例行检查", "private host note")
    assert hook(script, payload) == ""
    assert json.loads(hook(script, {"hook_event_name": "UserPromptSubmit", "prompt": "⏰ 10:30 例行检查"}))["hookSpecificOutput"]["additionalContext"] == "private host note"


@pytest.mark.parametrize("prompt", ['📬 项目 "quoted" \\ path 😀', "中文  多个空格\n第二行"])
def test_hook_matches_decoded_full_prompt_with_quotes_unicode_and_whitespace(tmp_path, prompt):
    hook_file = tmp_path / "stop-r1.jsonl"
    script = _hook_script(hook_file)
    _pending_note(SimpleNamespace(hook_file=hook_file), prompt, "details")
    result = hook(script, {"hook_event_name": "UserPromptSubmit", "prompt": " ".join(prompt.split())})
    assert json.loads(result)["hookSpecificOutput"]["additionalContext"] == "details"


def test_hook_bounds_pending_note_age_and_session(tmp_path):
    hook_file = tmp_path / "stop-r1.jsonl"
    script = _hook_script(hook_file)
    terminal = SimpleNamespace(hook_file=hook_file, session_id="session-a")
    _pending_note(terminal, "host-line", "details")
    assert hook(script, {"hook_event_name": "UserPromptSubmit", "session_id": "session-b", "prompt": "host-line"}) == ""
    result = hook(script, {"hook_event_name": "UserPromptSubmit", "session_id": "session-a", "prompt": "host-line"})
    assert json.loads(result)["hookSpecificOutput"]["additionalContext"] == "details"
    _pending_note(terminal, "host-line", "expired")
    pending = hook_file.with_suffix(".pending.json")
    body = json.loads(pending.read_text())
    body["expires_at"] = time.time() - 1
    pending.write_text(json.dumps(body))
    assert hook(script, {"hook_event_name": "UserPromptSubmit", "session_id": "session-a", "prompt": "host-line"}) == ""
    assert not pending.exists()


def test_hook_marks_the_exact_consumed_delivery_in_host_log(tmp_path):
    hook_file = tmp_path / "stop-r1.jsonl"
    script = _hook_script(hook_file)
    terminal = SimpleNamespace(hook_file=hook_file, session_id=None)
    delivery = _pending_note(terminal, "host-line", "details")
    hook(script, {"hook_event_name": "UserPromptSubmit", "prompt": "host-line"})
    first = json.loads(hook_file.read_text().splitlines()[0])
    assert first["attention_delivery_id"] == delivery
    assert first["attention_host_prompt"] is True
    hook(script, {"hook_event_name": "UserPromptSubmit", "prompt": "host-line"})
    second = json.loads(hook_file.read_text().splitlines()[1])
    assert "attention_delivery_id" not in second
    assert "attention_host_prompt" not in second


def test_concurrent_hooks_only_consume_the_note_once(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    hook_file = tmp_path / "stop-r1.jsonl"
    script = _hook_script(hook_file)
    _pending_note(SimpleNamespace(hook_file=hook_file), "host-line", "once")
    with ThreadPoolExecutor(max_workers=4) as pool:
        outputs = list(pool.map(lambda _: hook(script, {"hook_event_name": "UserPromptSubmit", "prompt": "host-line"}), range(4)))
    assert sum(bool(out) for out in outputs) == 1
    assert len(hook_file.read_text().splitlines()) == 4


def test_internal_cli_hook_entry_works_without_starting_a_service(tmp_path, monkeypatch, capsys):
    from io import StringIO
    from attention.cli import main
    hook_file = tmp_path / "stop-r1.jsonl"
    _pending_note(SimpleNamespace(hook_file=hook_file), "host-line", "details")
    monkeypatch.setattr("sys.stdin", StringIO(json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": "host-line"})))
    assert main(["terminal-hook", "--hook-file", str(hook_file)]) == 0
    assert json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"] == "details"


def test_frozen_hook_uses_packaged_backend_not_system_python(tmp_path, monkeypatch):
    # A packaged app without its tiny hook program, in a temporary folder: a real Attention installed in
    # /Applications on the machine running the tests must not change the answer.
    backend = tmp_path / "Attention.app/Contents/Resources/backend/attention-backend"
    backend.parent.mkdir(parents=True)
    backend.write_text("#!/bin/sh\n")
    backend.chmod(0o700)
    monkeypatch.setattr("sys.frozen", True, raising=False)
    monkeypatch.setattr("sys.executable", str(backend))
    script = _hook_script(tmp_path / "stop-r1.jsonl")
    assert "attention-backend terminal-hook --hook-file" in script.read_text()
    assert "terminal_hook.py" not in script.read_text()


def test_the_routine_check_waits_for_its_own_turn(case):
    """User feedback 2026-12-09: a 做完了 from Today went out with the 30-minute check, whose "nothing to report"
    reply swallowed it. What the user did goes first, on its own; the check follows in a later turn."""
    import asyncio
    from types import SimpleNamespace as NS
    from attention.contracts import RuntimeSettings
    from attention.daemon import build_host
    host = build_host(case.paths, RuntimeSettings())
    sent = []
    async def inject(key, line, ids, note=None):
        sent.append((line, ids))
    host.terminals = NS(can_inject=lambda key: True, get=lambda key: NS(delivery_id=None), terminals={},
                        deliveries=NS(prepare=lambda terminal, ids, inspection_cursor=None: "d1"), inject=inject)
    try:
        routine = event("timer", "timer.due", {"purpose": PERIODIC_PURPOSE})
        routine.event_id = "routine"
        done = event("user", "user.message", {"text": "Explicit item update from today's list: " + json.dumps({"item_id": "t1", "stage": "completed"})})
        asyncio.run(host._deliver_to_terminal([routine, done]))
        assert sent[-1][1] == [done.event_id] and "例行检查" not in sent[-1][0]
        asyncio.run(host._deliver_to_terminal([routine]))
        assert sent[-1][1] == ["routine"]
    finally:
        host.store.close()
