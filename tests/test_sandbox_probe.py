"""The shipped local probe must validate real allowed and denied operations without a model."""
import json
from pathlib import Path
import subprocess
import sys


def test_probe_checks_actual_local_boundaries():
    script = Path(__file__).resolve().parents[1] / "scripts" / "probe_sandbox.py"
    result = subprocess.run([sys.executable, "-I", str(script)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["ok"] is True
    assert data["checks"]["allowed_execution"] is True
    assert data["checks"]["read_denied"] is True
    assert data["checks"]["write_denied"] is True
    assert data["checks"]["network_denied"] is True
