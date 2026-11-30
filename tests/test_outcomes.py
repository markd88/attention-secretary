"""Breaks caught: a saved report moved outside its folder or changed afterwards."""
import pytest

from conftest import component
from attention.contracts import RunContext

CTX = RunContext(goal_id="g1", run_id="r1", actor_id="main", role="main", grant_id="grant1", fence=1)


def make_report(case, store):
    registry = component("attention.research.sources").SourceRegistry(store, case.paths)
    artifacts = component("attention.research.artifacts").ArtifactStore(store, case.paths)
    source = registry.register("g1", "https://example.org/project", b"Project description and claims", {"capture": "text"})
    artifact = artifacts.save("g1", "r1", b"Findings. [Source](https://example.org/project)", "report", [source])
    return artifacts, artifact


def test_artifact_path_escape_rejected(case, store):
    artifacts, artifact = make_report(case, store)
    with store.transaction() as connection:
        connection.execute("UPDATE artifacts SET path=? WHERE artifact_id=?", (str(case.outside), artifact.artifact_id))
    with pytest.raises(ValueError):
        artifacts.get(artifact.artifact_id, CTX)


def test_artifact_tampering_rejected(case, store):
    artifacts, artifact = make_report(case, store)
    artifact.path.write_text("changed contents")
    with pytest.raises(ValueError):
        artifacts.get(artifact.artifact_id, CTX)
