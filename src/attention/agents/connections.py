"""App-owned connection kits. Never edits a user's tool configuration implicitly."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import sys
import tempfile

from attention.agents.report_client import ReportClient, load_config


def private_json(path: Path, value):
    if path.is_symlink() or any(parent.is_symlink() for parent in path.parents):
        raise ValueError("Refuse symlinked private connection storage")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=".connection-")
    try:
        with os.fdopen(descriptor, "w") as stream:
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(name, 0o600)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def reporter_command(config, mode="mcp", tool="claude"):
    if getattr(sys, "frozen", False):
        prefix = [sys.executable, "reporter"]
    else:
        prefix = [sys.executable, "-I", str(Path(__file__).with_name("report_client.py"))]
    return [*prefix, "--config", str(config), "--mode", mode, "--tool", tool]


def connection_kit(host, ident, actor):
    execution = host.executions.get(ident)
    if actor.kind != "user":
        raise PermissionError("Connection setup requires explicit user control")
    root = host.artifacts.paths.root_dir.resolve()
    directory = root / "runtime" / "reporting" / ident
    config_path = directory / "reporter.json"
    token = None
    if config_path.exists():
        existing = load_config(config_path)
        try:
            if host.executions.authenticate(existing["token"]) == ident:
                token = existing["token"]
        except PermissionError:
            pass
    if token is None:
        token = host.executions.issue_token(ident, actor)["token"]
    locator = execution["locator"]
    config = {
        "execution_id": ident, "token": token,
        "endpoint_file": str(root / "runtime" / "reporting-endpoint.json"),
        "workspace": locator.get("workspace"),
        "session_id": locator.get("session_id"),
        "initial_sequence": execution["last_sequence"],
    }
    private_json(config_path, config)
    tool = execution["tool"] if execution["tool"] in {"claude", "cursor", "gemini"} else "claude"
    command = reporter_command(config_path, tool=tool)
    mcp = {"mcpServers": {"secretary_reporter": {"command": command[0], "args": command[1:]}}}
    hook = shlex.join(reporter_command(config_path, "hook", tool))
    if tool == "cursor":
        hooks = {"version": 1, "hooks": {"afterAgentResponse": [{"command": hook}]}}
    elif tool == "gemini":
        hooks = {"hooks": {"AfterAgent": [{"matcher": "*", "hooks": [
            {"name": "secretary-progress", "type": "command", "command": hook, "timeout": 10000}
        ]}]}}
    else:
        hooks = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": hook, "timeout": 10}]}]}}
    private_json(directory / "mcp.json", mcp)
    private_json(directory / "hooks.json", hooks)
    instructions = (
        "Connection kit created in private Host storage.\n"
        f"MCP configuration: {directory / 'mcp.json'}\n"
        f"Lifecycle configuration: {directory / 'hooks.json'}\n"
        "Merge only these entries into the selected project's tool settings; no global settings were changed.\n"
        "Use get_handoff, then report_progress for key changes. A report is not user approval.\n"
        "For lifecycle fallback, append <secretary-update>{\"kind\":\"milestone\","
        "\"summary\":\"high-level progress\",\"next_action\":\"next step\",\"evidence\":[]}</secretary-update>.\n"
        "The reporter stores undelivered events locally. It never reads raw private transcripts.\n"
        "This local kit is not a cloud relay. Remote execution needs a separately authorized transport."
    )
    return {"config_path": str(config_path), "mcp_path": str(directory / "mcp.json"),
            "hooks_path": str(directory / "hooks.json"), "instructions": instructions}


def drain_local_reports(host):
    """Recover app-owned local reporter outboxes after Host outages, without model calls."""
    root = host.artifacts.paths.root_dir.resolve() / "runtime" / "reporting"
    delivered = 0
    for execution in host.executions.iter_all():
        config_path = root / execution["execution_id"] / "reporter.json"
        if not config_path.is_file():
            continue
        client = None
        try:
            client = ReportClient(config_path)
            ident = host.executions.authenticate(client.config["token"])
            if ident != execution["execution_id"]:
                continue
            rows = client.connection.execute(
                "SELECT * FROM outbox WHERE state='pending' ORDER BY sequence LIMIT 20"
            ).fetchall()
            for row in rows:
                host.executions.receive(ident, json.loads(row["body"]))
                client.connection.execute(
                    "UPDATE outbox SET state='delivered' WHERE event_key=?", (row["event_key"],)
                )
                delivered += 1
        except (OSError, ValueError, PermissionError):
            continue
        finally:
            if client:
                client.close()
    return delivered
