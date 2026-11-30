"""Fail-closed PreToolUse bridge for explicitly enabled native public-source tools."""
import argparse
import json
from pathlib import Path
import sys
from urllib.parse import urlparse
from urllib.request import Request, urlopen


def check(context_ref: Path, hook_input: dict) -> dict:
    decision = "deny"
    if hook_input.get("tool_name") in {"WebSearch", "WebFetch"}:
        try:
            context = json.loads(context_ref.read_text(encoding="utf-8"))
            parsed = urlparse(context["origin"])
            if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port:
                raise ValueError("Nonlocal Host")
            payload = json.dumps({"name": hook_input["tool_name"], "arguments": hook_input.get("tool_input", {})}).encode()
            request = Request(context["origin"] + "/v1/tools/check", data=payload, method="POST",
                              headers={"Authorization": "Bearer " + context["capability"], "Content-Type": "application/json"})
            with urlopen(request, timeout=5) as response:
                result = json.load(response)
            decision = "allow" if result.get("verdict") == "allow" else "deny"
        except (OSError, ValueError, KeyError):
            pass
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                   "permissionDecisionReason": "Host-scoped public source policy"}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--context", type=Path, required=True)
    arguments = parser.parse_args()
    try:
        value = json.load(sys.stdin)
    except ValueError:
        value = {}
    print(json.dumps(check(arguments.context, value)))
