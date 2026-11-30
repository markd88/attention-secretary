"""Non-inference capability discovery; never reads or prints model credentials."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from attention.contracts import CapabilityReport


def diagnose(cli_path: Path | None = None) -> CapabilityReport:
    binary = str(cli_path) if cli_path is not None else shutil.which("claude")
    if not binary or not Path(binary).is_file() or not os.access(binary, os.X_OK):
        return CapabilityReport(blockers=["Claude Code executable is unavailable"])
    safe_env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LC_ALL") if key in os.environ}
    try:
        version = subprocess.run([binary, "--version"], stdin=subprocess.DEVNULL, capture_output=True,
                                 text=True, timeout=5, check=False, env=safe_env)
        help_result = subprocess.run([binary, "--help"], stdin=subprocess.DEVNULL, capture_output=True,
                                     text=True, timeout=5, check=False, env=safe_env)
    except (OSError, subprocess.TimeoutExpired):
        return CapabilityReport(cli_path=binary, blockers=["CLI discovery failed or timed out"])
    match = re.search(r"\b\d+\.\d+\.\d+\b", version.stdout) if version.returncode == 0 else None
    help_text = help_result.stdout if help_result.returncode == 0 else ""
    supports_stream = "--output-format" in help_text and "stream-json" in help_text
    return CapabilityReport(
        cli_path=binary, cli_version=match.group(0) if match else None,
        stream_json_supported=supports_stream, session_resume="--resume" in help_text,
        blockers=["Live model/MCP enforcement not verified"]
        + ([] if match and supports_stream else ["Required CLI flags/version unavailable"]),
    )
