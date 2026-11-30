"""Breaks caught: CLI startup performing work, silent discovery errors, secret stdout."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def test_doctor_is_json_without_model_execution(tmp_path):
    binary = tmp_path / "claude"
    binary.write_text(
        "#!/bin/sh\ncase \"$1\" in\n"
        "--version) printf '2.1.329 (Claude Code)\\n' ;;\n"
        "--help) printf '%s\\n' '--output-format stream-json --resume' ;;\n"
        "*) printf 'unexpected execution' >&2; exit 99 ;;\nesac\n"
    )
    binary.chmod(0o700)
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(ROOT / "src"),
           "ANTHROPIC_AUTH_TOKEN": "test-secret"}
    result = subprocess.run([sys.executable, "-m", "attention.cli", "doctor", "--json", "--cli-path", str(binary)],
                            capture_output=True, text=True, env=env, timeout=10)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["cli_version"] == "2.1.329"
    assert report["tool_boundary_verified"] is False
    assert "test-secret" not in result.stdout + result.stderr


def test_missing_cli_is_explicit_json_failure(tmp_path):
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(ROOT / "src")}
    result = subprocess.run([sys.executable, "-m", "attention.cli", "doctor", "--json", "--cli-path", str(tmp_path / "missing")],
                            capture_output=True, text=True, env=env, timeout=10)
    assert result.returncode == 2
    report = json.loads(result.stdout)
    assert report["cli_path"] is None
    assert report["blockers"]
