"""Portable reporting MCP and lifecycle hooks with a private durable outbox."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4


def load_config(path):
    path = Path(path)
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError("Reporting configuration must not contain symlinks")
    info = path.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > 16384:
        raise ValueError("Reporting configuration must be owner-private")
    config = json.loads(path.read_text())
    if not isinstance(config.get("token"), str) or len(config["token"]) < 32:
        raise ValueError("Reporting capability is missing")
    return config


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ReportClient:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.config = load_config(Path(path))
        self.database = self.path.with_suffix(".outbox.sqlite3")
        if self.database.is_symlink():
            raise ValueError("Refuse symlinked reporting outbox")
        self.connection = sqlite3.connect(self.database, isolation_level=None)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("CREATE TABLE IF NOT EXISTS outbox (event_key TEXT PRIMARY KEY,sequence INTEGER UNIQUE,body TEXT,state TEXT NOT NULL DEFAULT 'pending')")
        self.connection.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY,value TEXT)")
        self.database.chmod(0o600)

    def close(self):
        self.connection.close()

    def request(self, route, body=None):
        endpoint = Path(self.config["endpoint_file"])
        if any(part.is_symlink() for part in (endpoint, *endpoint.parents)):
            raise ValueError("Refuse symlinked reporting endpoint")
        info = endpoint.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > 4096:
            raise ValueError("Reporting endpoint must be owner-private")
        origin = json.loads(endpoint.read_text())["origin"]
        parsed = urlparse(origin)
        if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port
                or parsed.username or parsed.password or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
            raise ValueError("Reporting endpoint must be local loopback")
        request = Request(
            origin.rstrip("/") + route, method="GET" if body is None else "POST",
            data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": "Bearer " + self.config["token"], "Content-Type": "application/json"},
        )
        with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=5) as response:
            return json.loads(response.read(1024 * 1024))

    def enqueue(self, kind, summary, event_key=None, next_action="", evidence=None, session_id=None):
        if kind not in {"started", "milestone", "direction_changed", "blocked", "decision_needed", "result_ready", "turn_completed", "stopped"}:
            raise ValueError("Unsupported progress kind")
        if not isinstance(summary, str) or not summary.strip() or len(summary) > 12000:
            raise ValueError("Progress summary must be bounded and nonempty")
        if not isinstance(next_action, str) or len(next_action) > 4000:
            raise ValueError("Next action is too large")
        evidence = evidence or []
        if not isinstance(evidence, list) or len(evidence) > 50 or any(not isinstance(ref, str) or len(ref) > 4000 for ref in evidence):
            raise ValueError("Invalid evidence references")
        if session_id is not None and (not isinstance(session_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", session_id)):
            raise ValueError("Invalid session identifier")
        key = event_key or str(uuid4())
        if not isinstance(key, str) or not 1 <= len(key) <= 200:
            raise ValueError("Invalid report key")
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            old = self.connection.execute("SELECT body FROM outbox WHERE event_key=?", (key,)).fetchone()
            if old:
                previous = json.loads(old[0])
                if any(previous[name] != value for name, value in (
                    ("kind", kind), ("summary", summary), ("next_action", next_action), ("evidence", evidence)
                )):
                    raise ValueError("Report key has conflicting content")
                if previous.get("session_id") != session_id:
                    raise ValueError("Report key has conflicting session identity")
                self.connection.commit()
                return previous
            last = self.connection.execute("SELECT COALESCE(MAX(sequence),0) FROM outbox").fetchone()[0]
            sequence = max(last, self.config.get("initial_sequence", 0)) + 1
            body = {
                "event_key": key, "sequence": sequence, "kind": kind, "summary": summary,
                "next_action": next_action, "evidence": evidence,
                "occurred_at": datetime.now(timezone.utc).isoformat(),
            }
            if session_id is not None:
                body["session_id"] = session_id
            self.connection.execute("INSERT INTO outbox(event_key,sequence,body) VALUES (?,?,?)",
                                    (key, sequence, json.dumps(body, ensure_ascii=False, sort_keys=True)))
            self.connection.commit()
            return body
        except BaseException:
            if self.connection.in_transaction:
                self.connection.rollback()
            raise

    def flush(self):
        delivered = 0
        for row in self.connection.execute("SELECT * FROM outbox WHERE state='pending' ORDER BY sequence").fetchall():
            try:
                response = self.request("/v1/reporting/progress", json.loads(row["body"]))
                if not response.get("report_id"):
                    break
            except (OSError, ValueError):
                break
            self.connection.execute("UPDATE outbox SET state='delivered' WHERE event_key=?", (row["event_key"],))
            delivered += 1
        pending = self.connection.execute("SELECT COUNT(*) FROM outbox WHERE state='pending'").fetchone()[0]
        return {"delivered": delivered, "pending": pending}

    def hook(self, payload, tool):
        if not isinstance(payload, dict):
            raise ValueError("Lifecycle input must be an object")
        workspace = self.config.get("workspace")
        roots = payload.get("workspace_roots") or [payload.get("cwd")]
        if workspace and not any(root and Path(root).resolve() == Path(workspace).resolve() for root in roots):
            raise PermissionError("Lifecycle event came from another workspace")
        session = payload.get("session_id") or payload.get("conversation_id")
        expected = self.config.get("session_id")
        if expected and session != expected:
            raise PermissionError("Lifecycle event came from another session")
        text = payload.get("last_assistant_message") or payload.get("prompt_response") or payload.get("text") or ""
        if not isinstance(text, str):
            text = ""
        match = re.search(r"<secretary-update>\s*(\{.*?\})\s*</secretary-update>", text, re.S)
        key = "hook:" + hashlib.sha256(json.dumps(
            [session, payload.get("generation_id"), payload.get("hook_event_name"), text],
            sort_keys=True,
        ).encode()).hexdigest()
        if match:
            update = json.loads(match[1])
            self.enqueue(
                update.get("kind", "milestone"), update["summary"], key,
                update.get("next_action", ""), update.get("evidence", []), session,
            )
        else:
            self.enqueue(
                "turn_completed",
                "The execution completed a response without a structured milestone summary. Latest business progress is not confirmed.",
                key, session_id=session,
            )
        result = self.flush()
        # Hooks report what they actually observed; no raw transcript is read.
        if not match and not payload.get("stop_hook_active") and tool == "claude":
            return {"decision": "block", "reason": (
                "Before finishing, append a concise <secretary-update> JSON with kind, summary, "
                "next_action and evidence. Report key progress only; do not repeat technical details."
            )}
        return {}

    def serve_mcp(self):
        schema = {
            "type": "object", "additionalProperties": False,
            "properties": {
                "kind": {"type": "string"}, "summary": {"type": "string"},
                "event_key": {"type": "string"}, "next_action": {"type": "string"},
                "evidence": {"type": "array", "items": {"type": "string"}},
            }, "required": ["kind", "summary", "event_key"],
        }
        for line in sys.stdin:
            message = None
            try:
                message = json.loads(line)
                if not isinstance(message, dict):
                    raise ValueError("Invalid MCP message")
                if "id" not in message:
                    continue
                method = message.get("method")
                if method == "initialize":
                    result = {"protocolVersion": message.get("params", {}).get("protocolVersion", "2024-11-05"),
                              "capabilities": {"tools": {}}, "serverInfo": {"name": "secretary_reporter", "version": "1.0"}}
                elif method == "ping":
                    result = {}
                elif method == "tools/list":
                    result = {"tools": [
                        {"name": "get_handoff", "description": "Read this execution's scoped handoff", "inputSchema": {"type": "object", "additionalProperties": False}},
                        {"name": "report_progress", "description": "Durably report a milestone or blocker; does not authorize actions", "inputSchema": schema},
                    ]}
                elif method == "tools/call":
                    params = message.get("params", {})
                    if params.get("name") == "get_handoff":
                        body = self.request("/v1/reporting/handoff")
                    elif params.get("name") == "report_progress":
                        arguments = params.get("arguments", {})
                        body = {"queued": self.enqueue(**arguments)["event_key"], **self.flush()}
                    else:
                        raise ValueError("Unknown reporter tool")
                    result = {"content": [{"type": "text", "text": json.dumps(body, ensure_ascii=False)}]}
                else:
                    raise ValueError("Unsupported MCP method")
                answer = {"jsonrpc": "2.0", "id": message["id"], "result": result}
            except Exception:
                answer = {"jsonrpc": "2.0", "id": message.get("id") if isinstance(message, dict) else None,
                          "error": {"code": -32603, "message": "Scoped reporter request failed; queued reports remain local"}}
            print(json.dumps(answer, ensure_ascii=False), flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--mode", choices=["mcp", "hook", "flush"], default="mcp")
    parser.add_argument("--tool", choices=["claude", "cursor", "gemini"], default="claude")
    args = parser.parse_args(argv)
    client = ReportClient(args.config)
    try:
        if args.mode == "mcp":
            client.serve_mcp()
        elif args.mode == "hook":
            raw = sys.stdin.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                raise ValueError("Hook input is too large")
            print(json.dumps(client.hook(json.loads(raw), args.tool)), flush=True)
        else:
            print(json.dumps(client.flush()))
        return 0
    except (OSError, ValueError, PermissionError):
        print("Scoped reporting failed; no private content was printed.", file=sys.stderr)
        return 2
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
