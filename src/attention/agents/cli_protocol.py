"""Normalize CLI NDJSON into bound runtime events, never human authorization."""
from datetime import datetime, timezone
import json
import math
from uuid import uuid4

from attention.contracts import RuntimeEvent


class CliEventParser:
    def __init__(self, context, previous_cost: float | None = None, resumed: bool = False):
        self.context = context
        self.previous_cost = previous_cost
        self.resumed = resumed
        self.sequence = 0
        self.result = None
        self.session_id = None
        self.errors = []

    def _event(self, kind, payload):
        sequence = self.sequence
        self.sequence += 1
        return RuntimeEvent(event_id=str(uuid4()), source="agent" if self.context.role == "main" else "worker",
                            source_key=f"{self.context.run_id}:{sequence}", kind=kind,
                            goal_id=self.context.goal_id, run_id=self.context.run_id, sequence=sequence,
                            payload={**payload, "fence": self.context.fence}, created_at=datetime.now(timezone.utc))

    def parse_line(self, line: bytes) -> list[RuntimeEvent]:
        try:
            value = json.loads(line)
        except (json.JSONDecodeError, UnicodeError):
            self.errors.append("Invalid CLI JSON frame")
            return []
        if not isinstance(value, dict) or not isinstance(value.get("type"), str):
            self.errors.append("Invalid CLI frame envelope")
            return []
        kind = value["type"]
        if kind == "system" and value.get("subtype") == "init":
            self.session_id = value.get("session_id")
            return [self._event("agent.initialized", {"session_id": self.session_id, "tools": value.get("tools", []),
                                                      "mcp_servers": value.get("mcp_servers", [])})]
        if kind == "result":
            self.result = value
            self.session_id = value.get("session_id", self.session_id)
            return [self._event("agent.result", {"subtype": value.get("subtype"), "result": value.get("result", ""),
                                                 "is_error": value.get("is_error", False)})]
        if kind == "stream_event":
            delta = value.get("event", {}).get("delta", {})
            if delta.get("type") == "text_delta":
                return [self._event("agent.text_delta", {"text": delta.get("text", "")})]
            return []
        if kind == "user":
            return [self._event("agent.tool_result", {"message": value.get("message", {})})]
        if kind == "assistant":
            return [self._event("agent.message", {"message": value.get("message", {})})]
        if kind == "system" and value.get("subtype") == "thinking_tokens":
            return []  # Per-token counters: no display or audit value, and thousands per run.
        if kind == "system":
            return [self._event("agent.system", {"subtype": value.get("subtype"), "message": value.get("message", "")})]
        return []

    def finalize(self, exit_code: int) -> RuntimeEvent:
        success = (exit_code == 0 and self.result is not None and self.result.get("subtype") == "success"
                   and self.result.get("is_error") is not True and not self.errors)
        total = self.result.get("total_cost_usd") if self.result else None
        if not isinstance(total, (float, int)) or isinstance(total, bool) or not math.isfinite(total) or total < 0:
            total = None
        increment = None
        if total is not None:
            if self.previous_cost is not None and total >= self.previous_cost:
                increment = total - self.previous_cost
            elif not self.resumed:
                increment = total
        return self._event("run.finished", {"status": "success" if success else "failed", "exit_code": exit_code,
                                             "result": self.result.get("result", "") if self.result else "",
                                             "session_id": self.session_id, "session_total_cost": total,
                                             "run_cost_estimate": increment, "errors": list(self.errors)})
