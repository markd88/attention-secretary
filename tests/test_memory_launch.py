"""The memory files reach each tool for real: on start, on a switch from Claude to Codex, and after Claude compacts."""
import asyncio
import json
from pathlib import Path
import sys

import pytest

from attention.agents import codex
from test_codex_sessions import FAKE_CODEX, FAKE_CODEX_HOOKS, ready_argv
from test_secretary_terminal import USER, dispatch, office, ready_item, screen, secretary_context, tick, wait_for  # noqa: F401


@pytest.fixture
def both(office, tmp_path, monkeypatch):
    fake = tmp_path / "codex"
    fake.write_text("#!" + sys.executable + " -I\n" + FAKE_CODEX_HOOKS)
    fake.chmod(0o700)
    monkeypatch.setattr(codex, "find", lambda env: fake)
    monkeypatch.setattr(type(office[0]), "tools_available", lambda self: {"claude": True, "codex": True})
    monkeypatch.setattr(type(office[0]), "_codex_hooks_ready", lambda self: True)
    return office[0]


def call(host, name, **arguments):
    result = asyncio.run(host.dispatcher.call(secretary_context(host), name, arguments))
    assert result["status"] == "ok", result
    return result["result"]


def compact_hooks(argv):
    hooks = json.loads(Path(argv[argv.index("--settings") + 1]).read_text())["hooks"]
    return [(group["matcher"], group["hooks"][0]["command"]) for group in hooks["SessionStart"]]


def test_what_the_secretary_knew_on_claude_it_knows_on_codex(both):
    host = both
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    argv = ready_argv(host)
    assert "write_memory" in Path(argv[argv.index("--system-prompt-file") + 1]).read_text()
    (matcher, command), = compact_hooks(argv)
    assert matcher == "compact" and "now.md" in command
    call(host, "write_memory", text="- 会议笔记用户自己在推进，别催\n")
    host.terminals.close_now("secretary")
    host.set_task_tool(USER, "codex")
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    rules = next(v for v in ready_argv(host) if v.startswith("developer_instructions="))
    assert "会议笔记用户自己在推进，别催" in rules


def test_a_task_takes_its_file_to_the_other_tool(both):
    host = both
    item = ready_item(host)
    old = dispatch(host, item["id"], "Compare winners")
    assert wait_for(lambda: "READY" in screen(host, old), host)
    argv = ready_argv(host, old)
    assert "nothing written yet" in Path(argv[argv.index("--system-prompt-file") + 1]).read_text()
    assert "tasks" in compact_hooks(argv)[0][1]
    call(host, "write_memory", file=item["id"], text="## 查到的\n- 英文课用 Qwen 最好\n")
    moved = asyncio.run(host.switch_task_tool(USER, item["id"], "codex"))["terminal"]
    assert wait_for(lambda: "READY" in screen(host, moved), host)
    rules = next(v for v in ready_argv(host, moved) if v.startswith("developer_instructions="))
    assert "英文课用 Qwen 最好" in rules


def test_a_project_task_gets_its_file_too(both, tmp_path):
    host = both
    item = ready_item(host)
    call(host, "write_memory", file=item["id"], text="## 查到的\n- 端口是 8080\n")
    project = tmp_path / "shop"
    project.mkdir()
    with host.store.transaction() as db:
        db.execute("UPDATE business_records SET body_json=json_set(body_json,'$.project_dir',?) WHERE id=?", (str(project), item["id"]))
    ident = dispatch(host, item["id"], "Build it")
    assert wait_for(lambda: "READY" in screen(host, ident), host)
    argv = ready_argv(host, ident)
    assert "端口是 8080" in argv[argv.index("--append-system-prompt") + 1]
