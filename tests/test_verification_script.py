"""Release checks reject stale build manifests, missing resources and failed checks."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def verifier():
    path = ROOT / "scripts/verify.py"
    assert path.exists(), "Whole-product verification runner is missing"
    spec = importlib.util.spec_from_file_location("dd_verify", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_verify_rejects_missing_app_bundle(tmp_path):
    result = verifier().package_checks(tmp_path / "missing.app", ROOT)
    assert result["ok"] is False
    assert "missing" in result["reason"].lower()


def test_source_fingerprint_changes_when_implementation_changes(tmp_path):
    module = verifier()
    (tmp_path / "src").mkdir()
    path = tmp_path / "src/example.py"
    path.write_text("print('first')")
    before = module.source_fingerprint(tmp_path)
    path.write_text("print('second')")
    assert module.source_fingerprint(tmp_path) != before
