"""Breaks caught: stale delegated tools, ambient authority and non-JSON stdio."""
import asyncio
import json
from pathlib import Path
import subprocess
import sys

from conftest import component
from attention.contracts import ActionCheck, RunContext

CTX = RunContext(goal_id="g1", run_id="r1", actor_id="main", role="main", grant_id="grant1", fence=1)


class DenyingPolicy:
    def __init__(self, root):
        self.repo = type("Repo", (), {"runtime_root": root})()
    def check(self, context, name, args):
        return ActionCheck(verdict="deny", reason="revoked")


def test_stale_context_tool_denied(tmp_path):
    cls = component("attention.agents.tool_bridge").HostToolDispatcher
    side_effects = []
    bridge = cls(DenyingPolicy(tmp_path), {"write_file": lambda **args: side_effects.append(args)})
    result = asyncio.run(bridge.call(CTX, "write_file", {"path": "somewhere"}))
    assert result["status"] == "denied"
    assert side_effects == []


def test_mcp_config_only_declares_bound_host(tmp_path):
    cls = component("attention.agents.tool_bridge").HostToolDispatcher
    bridge = cls(DenyingPolicy(tmp_path), {"get_goal": lambda **args: {}})
    path = bridge.render_mcp_config(CTX, {"origin": "http://127.0.0.1:9", "capability": "test-run-cap"})
    data = json.loads(path.read_text())
    assert set(data["mcpServers"]) == {"attention"}
    assert "test-run-cap" not in " ".join(data["mcpServers"]["attention"]["args"])


def test_stdio_initialization_and_tool_list_are_json_only(tmp_path):
    module = component("attention.agents.mcp_stdio")
    context = tmp_path / "context.json"
    context.write_text(json.dumps({"origin": "http://127.0.0.1:9", "capability": "test",
                                   "tools": [{"name": "get_goal", "description": "Get goal", "inputSchema": {"type": "object"}}]}))
    payload = '\n'.join(json.dumps(row) for row in [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    ]) + '\n'
    result = subprocess.run([sys.executable, "-I", module.__file__, "--context", str(context)],
                            input=payload, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    assert rows[0]["id"] == 1
    assert rows[1]["result"]["tools"][0]["name"] == "get_goal"


def test_packaged_mcp_uses_backend_stdio_command(tmp_path, monkeypatch):
    cls = component("attention.agents.tool_bridge").HostToolDispatcher
    bridge = cls(DenyingPolicy(tmp_path), {"get_goal": lambda **args: {}})
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    path = bridge.render_mcp_config(CTX, {"origin": "http://127.0.0.1:9", "capability": "test-run-cap"})
    command = json.loads(path.read_text())["mcpServers"]["attention"]
    assert command["args"][0] == "mcp-stdio"
    assert command["command"] == sys.executable


def test_hook_denies_when_host_unavailable(tmp_path):
    module = component("attention.agents.hook_bridge")
    context = tmp_path / "context.json"
    context.write_text(json.dumps({"origin": "http://127.0.0.1:9", "capability": "test"}))
    result = module.check(context, {"tool_name": "Bash", "tool_input": {"command": "echo test"}})
    assert result["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_mcp_schema_exposes_arguments_but_not_host_context(tmp_path):
    cls = component("attention.agents.tool_bridge").HostToolDispatcher
    def write_file(context, path: str, content: str):
        return {}
    bridge = cls(DenyingPolicy(tmp_path), {"write_file": write_file})
    path = bridge.render_mcp_config(CTX, {"origin":"http://127.0.0.1:9", "capability":"test"})
    config = json.loads(path.read_text())
    bound = json.loads(Path(config["mcpServers"]["attention"]["args"][-1]).read_text())
    schema = bound["tools"][0]["inputSchema"]
    assert set(schema["required"]) == {"path", "content"}
    assert "context" not in schema["properties"]
    assert schema["additionalProperties"] is False


def test_malformed_stdio_frame_does_not_crash_or_reuse_previous_id(tmp_path):
    module = component("attention.agents.mcp_stdio")
    context = tmp_path / "context.json"
    context.write_text(json.dumps({"origin": "http://127.0.0.1:9", "capability": "test", "tools": []}))
    payload = 'not-json\n' + json.dumps({"jsonrpc": "2.0", "id": 3, "method": "ping"}) + '\n'
    result = subprocess.run([sys.executable, "-I", module.__file__, "--context", str(context)],
                            input=payload, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    assert rows[0]["id"] is None
    assert "error" in rows[0]
    assert rows[1]["id"] == 3
    assert rows[1]["result"] == {}
