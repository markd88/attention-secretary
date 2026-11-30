"""Breaks caught: invalid actors, naive events, ineffective limits and credential serialization."""
from __future__ import annotations

from datetime import datetime

import pytest
from pydantic import ValidationError

from conftest import component


def test_actor_kind_is_validated():
    models = component("attention.contracts")
    with pytest.raises(ValidationError):
        models.ActorContext(kind="administrator", actor_id="fake", run_id=None)


def test_event_requires_aware_time():
    models = component("attention.contracts")
    with pytest.raises(ValidationError):
        models.RuntimeEvent(event_id="e1", source="user", source_key="m1", kind="user.message",
                            goal_id=None, run_id=None, sequence=None, payload={}, created_at=datetime(2026, 11, 20))


def test_zero_worker_limit_cannot_activate_execution():
    models = component("attention.contracts")
    with pytest.raises(ValidationError):
        models.RuntimeSettings(worker_limit=0)
    with pytest.raises(ValidationError):
        models.RuntimeSettings(max_turns=True)


def test_profile_secret_is_not_serialized_or_represented(tmp_path):
    models = component("attention.contracts")
    profile = models.ConnectionProfile(profile_id="p1", cli_path=tmp_path / "claude", model=None,
                                       host_env={"ANTHROPIC_API_KEY": "fixture-secret"})
    assert "fixture-secret" not in repr(profile)
    assert "fixture-secret" not in profile.model_dump_json()
    assert profile.host_env["ANTHROPIC_API_KEY"] == "fixture-secret"


def test_runtime_paths_do_not_create_directories(tmp_path):
    models = component("attention.config")
    paths = models.RuntimePaths(root_dir=tmp_path / "state")
    assert paths.database_path() == tmp_path / "state" / "runtime" / "runtime.sqlite3"
    assert paths.workspace_root() == tmp_path / "state" / "workspaces"
    assert paths.artifact_root() == tmp_path / "state" / "artifacts"
    assert not (tmp_path / "state").exists()
