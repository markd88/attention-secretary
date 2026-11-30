"""Breaks caught: unauthorized connection changes, arbitrary env inheritance and credential display."""
import pytest

from conftest import component
from attention.contracts import ActorContext


def test_profile_secrets_not_in_repr_api_or_command_env(tmp_path):
    resolver = component("attention.agents.profile").ProfileResolver()
    binary = tmp_path / "claude"
    binary.write_text("#!/bin/sh\nexit 0\n")
    binary.chmod(0o700)
    profile = resolver.resolve({"profile_id": "current", "cli_path": str(binary), "model": "selected-model",
                                "env": {"ANTHROPIC_AUTH_TOKEN": "fixture-private"}},
                               ActorContext(kind="user", actor_id="ui", run_id=None))
    assert profile.model == "selected-model"
    assert "fixture-private" not in profile.model_dump_json()
    assert "fixture-private" not in repr(profile)


def test_worker_cannot_select_connection(tmp_path):
    resolver = component("attention.agents.profile").ProfileResolver()
    with pytest.raises(PermissionError):
        resolver.resolve({"cli_path": str(tmp_path / "claude")}, ActorContext(kind="worker", actor_id="w1", run_id="r1"))


def test_unrelated_environment_not_accepted(tmp_path):
    resolver = component("attention.agents.profile").ProfileResolver()
    with pytest.raises(ValueError):
        resolver.resolve({"cli_path": str(tmp_path / "claude"), "env": {"SSH_AUTH_SOCK": "private"}},
                         ActorContext(kind="user", actor_id="ui", run_id=None))
