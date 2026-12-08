"""Build scripts choose stable or dev at build time; stable output stays as it was."""
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from build_backend import prepare_sources  # noqa: E402


def test_stable_uses_repository_sources(tmp_path):
    assert prepare_sources(ROOT, tmp_path, "stable") == ROOT / "src"


def test_dev_rewrites_a_copy_only(tmp_path):
    src = prepare_sources(ROOT, tmp_path, "dev")
    assert src == tmp_path / "src"
    assert 'CHANNEL = "dev"' in (src / "attention/channel.py").read_text()
    assert 'CHANNEL = "stable"' in (ROOT / "src/attention/channel.py").read_text()


def test_dev_rewrite_requires_marker(tmp_path):
    fake = tmp_path / "repo"
    (fake / "src/attention").mkdir(parents=True)
    (fake / "src/attention/channel.py").write_text("CHANNEL='stable'\n")
    with pytest.raises(ValueError):
        prepare_sources(fake, tmp_path / "work", "dev")


def test_unknown_channel_rejected(tmp_path):
    with pytest.raises(ValueError):
        prepare_sources(ROOT, tmp_path, "beta")
