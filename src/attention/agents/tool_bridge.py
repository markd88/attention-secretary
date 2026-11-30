"""All Host tools validate the bound context; tool arguments never create authority."""
from __future__ import annotations

import hashlib
import inspect
import json
from pathlib import Path
import sys
from urllib.parse import urlparse
from typing import Any, get_type_hints
from pydantic import ConfigDict, ValidationError, create_model


class HostToolDispatcher:
    def __init__(self, policy, handlers: dict, endpoint: dict | None = None):
        self.policy, self.handlers = policy, handlers
        self.runtime_root = policy.repo.runtime_root
        self.endpoint = endpoint
        self.tool_names = ["mcp__attention__" + name for name in handlers]
        self.schemas = {}
        for name, handler in handlers.items():
            hints = get_type_hints(handler, include_extras=True)
            fields = {}
            for key, parameter in inspect.signature(handler).parameters.items():
                if key == "context" or parameter.kind in {inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD}:
                    continue
                fields[key] = (hints.get(key, Any), ... if parameter.default is inspect.Parameter.empty else parameter.default)
            self.schemas[name] = create_model("Tool_" + name, __config__=ConfigDict(extra="forbid"), **fields)

    async def call(self, context, name: str, arguments: dict) -> dict:
        if name not in self.handlers or "context" in arguments:
            return {"status": "denied", "reason": "Unregistered tool or forged context"}
        check = self.policy.check(context, name, arguments)
        if check.verdict != "allow":
            return {"status": "denied" if check.verdict == "deny" else "decision_required", "reason": check.reason}
        try:
            parsed = self.schemas[name].model_validate(arguments).model_dump()
        except ValidationError as error:
            return {"status": "error", "reason": "Tool arguments do not match the declared schema",
                    "fields": [{"field": ".".join(map(str, item["loc"])), "message": item["msg"]}
                               for item in error.errors(include_input=False, include_url=False)]}
        result = self.handlers[name](context=context, **parsed)
        if inspect.isawaitable(result):
            result = await result
        return {"status": "ok", "result": result}

    def render_mcp_config(self, context, endpoint: dict) -> Path:
        parsed = urlparse(endpoint["origin"])
        if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port:
            raise ValueError("Host MCP endpoint must be local loopback")
        directory = self.runtime_root / "cli" / "contexts"
        if directory.is_symlink():
            raise ValueError("Refuse symlinked CLI context directory")
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        name = hashlib.sha256(context.run_id.encode()).hexdigest()
        context_path = directory / (name + "-context.json")
        tools = [{"name": name, "description": inspect.getdoc(handler) or "Goal-scoped Host tool " + name,
                  "inputSchema": self.schemas[name].model_json_schema()} for name, handler in self.handlers.items()]
        bound = dict(endpoint)
        if getattr(self, "token_issuer", None):
            bound["capability"] = self.token_issuer(context)
        if not bound.get("capability"):
            raise ValueError("Host must issue a Run-bound capability")
        context_path.write_text(json.dumps({**bound, "context": context.model_dump(mode="json"), "tools": tools}), encoding="utf-8")
        context_path.chmod(0o600)
        args = ["mcp-stdio"] if getattr(sys, "frozen", False) else ["-I", str(Path(__file__).with_name("mcp_stdio.py"))]
        config = {"mcpServers": {"attention": {"type": "stdio", "command": sys.executable,
                  "args": [*args, "--context", str(context_path)]}}}
        path = directory / (name + "-mcp.json")
        path.write_text(json.dumps(config), encoding="utf-8")
        path.chmod(0o600)
        return path
