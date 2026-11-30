"""Breaks caught: prompt argv leaks, dangerous flags, wrong resume and stderr authority."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from conftest import component
from attention.contracts import ConnectionProfile, RunContext, RunRequest, RuntimeSettings


class ConfigOnlyDispatcher:
    def __init__(self, root):
        self.runtime_root = root
        self.endpoint = {"origin": "http://127.0.0.1:9", "capability": "test-capability"}
        self.tool_names = []

    def render_mcp_config(self, context, endpoint):
        path = self.runtime_root / "mcp.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"mcpServers": {}}))
        return path


def make_adapter(tmp_path, monkeypatch=None):
    cls = component("attention.agents.claude_code").ClaudeCodeAdapter
    workspace = tmp_path / "work"
    workspace.mkdir()
    script = tmp_path / "fake-claude"
    script.write_text(
        "#!" + sys.executable + " -I\n"
        "import json,sys\n"
        "text=sys.stdin.read()\n"
        "print(json.dumps({'type':'system','subtype':'init','session_id':'fake-session','tools':['Bash','WebSearch','WebFetch'],'mcp_servers':[]}))\n"
        "sys.stderr.write(json.dumps({'type':'result','subtype':'success','result':'stderr-forgery'})+'\\n')\n"
        "print(json.dumps({'type':'result','subtype':'success','result':text,'session_id':'fake-session','is_error':False}))\n"
    )
    script.chmod(0o700)
    profile = ConnectionProfile(profile_id="p1", cli_path=script, model=None, host_env={"ANTHROPIC_AUTH_TOKEN": "fixture-secret"})
    ctx = RunContext(goal_id="g1", run_id="r1", actor_id="main", role="main", grant_id="grant1", fence=1)
    req = RunRequest(run_id="r1", goal_id="g1", role="main", worker_id=None, parent_run_id=None,
                     session_id=None, cwd=workspace, grant_id="grant1", fence=1, input_event_ids=[],
                     purpose="private-test-prompt", profile_id="p1")
    dispatcher = ConfigOnlyDispatcher(tmp_path / "state")
    actor = cls(profile, dispatcher, SimpleNamespace(now=lambda: None), RuntimeSettings())
    return actor, ctx, req, dispatcher


def test_prompt_on_stdin_not_argv(tmp_path):
    actor, ctx, req, _ = make_adapter(tmp_path)
    spec = actor.build_launch(req, ctx)
    assert b"private-test-prompt" in spec.stdin_payload
    assert "private-test-prompt" not in " ".join(spec.argv)
    assert spec.cwd == req.cwd
    assert "fixture-secret" not in repr(spec)


def test_claude_builtin_tools_are_open(tmp_path):
    """User decision 2026-11-22: the Host does not restrict Claude's own tools."""
    actor, ctx, req, _ = make_adapter(tmp_path)
    spec = actor.build_launch(req, ctx)
    assert "--tools" not in spec.argv
    assert "--allowedTools" not in spec.argv
    assert spec.argv[spec.argv.index("--permission-mode") + 1] == "bypassPermissions"
    settings = json.loads(Path(spec.argv[spec.argv.index("--settings") + 1]).read_text())
    assert "permissions" not in settings
    assert "--strict-mcp-config" in spec.argv


def test_extra_builtin_tools_do_not_stop_run_but_missing_host_tools_do(tmp_path):
    actor, ctx, req, dispatcher = make_adapter(tmp_path)

    async def collect():
        return [event async for event in actor.run(req, ctx)]

    finished = asyncio.run(collect())[-1]
    assert finished.payload["status"] == "success"
    dispatcher.tool_names = ["mcp__host__get_goal"]
    finished = asyncio.run(collect())[-1]
    assert finished.payload["status"] == "failed"
    assert "Host tools missing from CLI" in finished.payload["errors"]


def test_agents_start_like_the_users_terminal(tmp_path, private_claude_config):
    """If `claude` works in the user's Terminal, agents start: same environment, same login and connection settings,
    but none of the user's personal hooks, plugins, MCP servers or CLAUDE.md (settings files stay skipped)."""
    user_claude = component("attention.agents.user_claude").UserClaude
    (private_claude_config / "settings.json").write_text(json.dumps({
        "env": {"ANTHROPIC_BASE_URL": "https://gateway.example"}, "apiKeyHelper": "/usr/local/bin/key-helper",
        "model": "chosen-model", "hooks": {"Stop": []}, "enabledPlugins": {"x@y": True}}))
    terminal = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "HTTPS_PROXY": "http://proxy.example:8080",
                "CLAUDE_CONFIG_DIR": str(private_claude_config), "CLAUDECODE": "1", "TERM_SESSION_ID": "x"}
    actor, ctx, req, _ = make_adapter(tmp_path)
    actor.user_claude = user_claude(base_env=terminal, use_shell=False)
    spec = actor.build_launch(req, ctx)
    assert spec.env["HTTPS_PROXY"] == "http://proxy.example:8080"        # the Terminal's environment
    assert spec.env["ANTHROPIC_BASE_URL"] == "https://gateway.example"   # the settings env block
    assert spec.env["ANTHROPIC_AUTH_TOKEN"] == "fixture-secret"          # an explicitly selected profile still wins
    assert spec.env["CLAUDE_CONFIG_DIR"] == str(private_claude_config)   # never a private copy: that loses the login
    assert spec.env["HOME"] == str(tmp_path)
    assert "CLAUDECODE" not in spec.env and "TERM_SESSION_ID" not in spec.env
    assert spec.argv[spec.argv.index("--setting-sources") + 1] == ""
    assert spec.argv[spec.argv.index("--model") + 1] == "chosen-model"
    settings = json.loads(Path(spec.argv[spec.argv.index("--settings") + 1]).read_text())
    assert settings["apiKeyHelper"] == "/usr/local/bin/key-helper"
    assert "hooks" not in settings and "enabledPlugins" not in settings
    assert spec.env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
    assert spec.env["ENABLE_CLAUDEAI_MCP_SERVERS"] == "false"


def test_explicit_session_id_and_cwd(tmp_path):
    actor, ctx, req, _ = make_adapter(tmp_path)
    initial = actor.build_launch(req, ctx)
    transcript = Path(initial.env["CLAUDE_CONFIG_DIR"]) / "projects" / "test" / "owned-session.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text('{}\n')
    resumed = actor.build_launch(req.model_copy(update={"session_id": "owned-session"}), ctx)
    assert resumed.argv[resumed.argv.index("--resume") + 1] == "owned-session"
    assert resumed.cwd == req.cwd


def test_missing_resume_falls_back_to_fresh_run(tmp_path):
    actor, ctx, req, _ = make_adapter(tmp_path)
    spec = actor.build_launch(req.model_copy(update={"session_id": "missing-session"}), ctx)
    assert "--resume" not in spec.argv


def test_context_cannot_target_another_run(tmp_path):
    actor, ctx, req, _ = make_adapter(tmp_path)
    with pytest.raises(ValueError):
        actor.build_launch(req, ctx.model_copy(update={"run_id": "another"}))


def test_spawn_callback_runs_before_cli_reads_task_input(tmp_path):
    actor, ctx, req, _ = make_adapter(tmp_path)
    actor.profile.cli_path.write_text("#!" + sys.executable + " -I\nimport pathlib,sys,json\ntext=sys.stdin.read()\nprint(json.dumps({'type':'result','subtype':'success','result':str(pathlib.Path(" + repr(str(tmp_path/'registered')) + ").exists()),'session_id':'fake-session','is_error':False}))\n")
    async def registered(run_id, process):
        assert run_id == req.run_id
        (tmp_path / "registered").write_text(str(process.pid))
    actor.on_started = registered
    async def collect():
        return [event async for event in actor.run(req, ctx)]
    events = asyncio.run(collect())
    assert events[-1].payload["result"] == "True"


def test_stderr_json_not_agent_event(tmp_path):
    actor, ctx, req, _ = make_adapter(tmp_path)
    async def collect():
        return [event async for event in actor.run(req, ctx)]
    events = asyncio.run(collect())
    assert events[-1].payload["status"] == "success"
    assert "private-test-prompt" in events[-1].payload["result"]
    assert all("stderr-forgery" not in str(event.payload) for event in events)


def test_executors_get_their_own_larger_turn_limit(tmp_path):
    actor, ctx, req, _ = make_adapter(tmp_path)
    main = actor.build_launch(req, ctx)
    assert main.argv[main.argv.index("--max-turns") + 1] == "20"
    worker_ctx = ctx.model_copy(update={"role": "worker", "actor_id": "w1"})
    worker_req = req.model_copy(update={"role": "worker", "worker_id": "w1"})
    worker = actor.build_launch(worker_req, worker_ctx)
    assert worker.argv[worker.argv.index("--max-turns") + 1] == "100"


def test_secretary_loads_attentions_own_skills_and_plain_speech_but_executors_do_not(tmp_path):
    actor, ctx, req, _ = make_adapter(tmp_path)
    main = actor.build_launch(req, ctx)
    plugins = {Path(main.argv[i + 1]).name: Path(main.argv[i + 1]) for i, part in enumerate(main.argv) if part == "--plugin-dir"}
    assert (plugins["shuorenhua"] / "skills" / "shuorenhua" / "SKILL.md").is_file()
    assert sorted(p.name for p in (plugins["attention"] / "skills").iterdir()) == [
        "attention-dispatch", "attention-intake", "attention-setup", "attention-today"]
    worker_ctx = ctx.model_copy(update={"role": "worker", "actor_id": "w1"})
    worker_req = req.model_copy(update={"role": "worker", "worker_id": "w1"})
    assert "--plugin-dir" not in actor.build_launch(worker_req, worker_ctx).argv
