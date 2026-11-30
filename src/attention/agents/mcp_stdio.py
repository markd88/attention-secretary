"""Small documented MCP stdio transport; no model SDK, no authority from tool arguments."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from urllib.parse import urlparse
from urllib.request import Request, urlopen


def serve(context_ref: Path) -> int:
    context = json.loads(context_ref.read_text(encoding="utf-8"))
    origin = context["origin"]
    parsed = urlparse(origin)
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port:
        return 2
    tools = context.get("tools", [])
    names = {tool["name"] for tool in tools}
    for line in sys.stdin:
        message = None
        try:
            message = json.loads(line)
            if not isinstance(message, dict):
                raise ValueError("MCP message must be an object")
            if "id" not in message:
                continue
            method = message.get("method")
            if method == "initialize":
                result = {"protocolVersion": message.get("params", {}).get("protocolVersion", "2024-11-05"),
                          "capabilities": {"tools": {}}, "serverInfo": {"name": "attention", "version": "0.1.0"}}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": tools}
            elif method == "tools/call":
                params = message.get("params", {})
                if params.get("name") not in names:
                    raise ValueError("Unknown bound tool")
                payload = json.dumps({"name": params["name"], "arguments": params.get("arguments", {})}).encode()
                request = Request(origin + "/v1/tools/call", data=payload, method="POST",
                                  headers={"Authorization": "Bearer " + context["capability"], "Content-Type": "application/json"})
                with urlopen(request, timeout=30) as response:
                    body = json.load(response)
                result = {"content": [{"type": "text", "text": json.dumps(body, ensure_ascii=False)}],
                          "isError": body.get("status") in {"denied", "error"}}
            else:
                raise ValueError("Unsupported MCP method")
            answer = {"jsonrpc": "2.0", "id": message["id"], "result": result}
        except Exception:
            answer = {"jsonrpc": "2.0", "id": message.get("id") if isinstance(message, dict) else None,
                      "error": {"code": -32603, "message": "Host tool call failed or was denied"}}
        print(json.dumps(answer, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--context", required=True, type=Path)
    raise SystemExit(serve(parser.parse_args().context))
