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


def test_stable_info_plist_unchanged():
    import re
    from build_app import render_info_plist
    template = (ROOT / "native/Info.plist").read_text()
    today = re.sub(r"(<key>CFBundleShortVersionString</key><string>)[^<]*(</string>)", r"\g<1>9.9.9\g<2>", template)
    assert render_info_plist(template, "9.9.9", "stable") == today


def test_dev_info_plist_identity():
    import plistlib
    from build_app import render_info_plist
    info = plistlib.loads(render_info_plist((ROOT / "native/Info.plist").read_text(), "9.9.9", "dev").encode())
    assert info["CFBundleIdentifier"] == "local.attention.app.dev"
    assert info["CFBundleName"] == info["CFBundleDisplayName"] == "Attention Dev"
    assert info["AttentionChannel"] == "dev"
    assert info["CFBundleShortVersionString"] == "9.9.9"
    assert info["CFBundleExecutable"] == "Attention"


def test_backend_channel_must_match(tmp_path):
    import json
    from build_app import build
    backend = tmp_path / "backend"
    backend.mkdir()
    (backend / "build-info.json").write_text(json.dumps({}))  # no channel field: a stable backend
    with pytest.raises(ValueError):
        build(tmp_path / "out/Attention Dev.app", backend=backend, channel="dev")
    (backend / "build-info.json").write_text(json.dumps({"channel": "dev"}))
    with pytest.raises(ValueError):
        build(tmp_path / "out/Attention.app", backend=backend, channel="stable")
    assert not (tmp_path / "out").exists()   # refused before anything was built


def test_dev_default_output():
    from build_app import default_output
    assert default_output("stable") == ROOT / "dist/Attention.app"
    assert default_output("dev") == ROOT / "dist/Attention Dev.app"


DEV_BACKEND = ROOT / "dist/Attention Dev.app/Contents/Resources/backend"


@pytest.mark.skipif(not (DEV_BACKEND / "attention-backend").exists(), reason="Run build_app.py --channel dev first")
def test_bundled_channel_reads_the_frozen_backend():
    from build_backend import bundled_channel
    assert bundled_channel(DEV_BACKEND) == "dev"


def test_bundled_channel_rejects_a_folder_without_a_backend(tmp_path):
    from build_backend import bundled_channel
    with pytest.raises(ValueError):
        bundled_channel(tmp_path)
