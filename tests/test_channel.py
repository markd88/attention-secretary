"""Stable and dev builds of Attention never share a background service or a data folder."""
from pathlib import Path

import pytest

from attention import channel, daemon, release


def test_repository_channel_is_stable():
    assert channel.CHANNEL == "stable"


def test_channel_values():
    home = Path("/h")
    assert channel.service_label("stable") == "ai.attention.host"
    assert channel.service_label("dev") == "ai.attention.host.dev"
    assert channel.default_root("stable", home) == home / ".attention"
    assert channel.default_root("dev", home) == home / ".attention-dev"


def test_unknown_channel_rejected():
    with pytest.raises(ValueError):
        channel.service_label("beta")
    with pytest.raises(ValueError):
        channel.default_root("beta", Path("/h"))


def test_launch_label_follows_channel():
    assert daemon.LAUNCH_LABEL == channel.service_label()


def test_source_run_defaults_to_dev_root():
    home = Path("/h")
    assert channel.cli_default_root(frozen=False, home=home) == home / ".attention-dev"
    assert channel.cli_default_root(frozen=True, home=home) == home / ".attention"


def test_cli_root_default_is_never_stable_from_source(monkeypatch, tmp_path):
    from attention import cli
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for command in (["serve"], ["stop"], ["install"], ["check"]):
        assert cli.build_parser().parse_args(command).root_dir == tmp_path / ".attention-dev"


def test_update_check_never_due_on_dev(store, case, monkeypatch):
    monkeypatch.setattr(release, "REPOSITORY", "owner/repo")
    monkeypatch.setattr(release, "CHANNEL", "dev")
    check = release.UpdateCheck(store, case.clock, fetch=lambda: {"version": "99.0.0"})
    assert check.due() is False
