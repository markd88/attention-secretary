from pathlib import Path
import shutil
import subprocess
import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_actual_autosave_dedup_coalescing_composition_and_retry():
    if not shutil.which("node"):
        pytest.skip("node is required")
    result = subprocess.run(["node",str(ROOT / "tests/js/autosave_harness.js"),str(ROOT / "src/attention/resources/web/secretary.js")], capture_output=True,text=True,timeout=15)
    assert result.returncode == 0,result.stderr
