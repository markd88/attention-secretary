"""Owned immutable artifacts; metadata paths are not arbitrary filesystem access."""
import hashlib
import json
from pathlib import Path
from uuid import uuid4

from attention.contracts import ArtifactRecord
from attention.runtime.store import encode


class ArtifactStore:
    def __init__(self, store, paths):
        self.store, self.paths = store, paths

    def save(self, goal_id: str, run_id: str, content: bytes, kind: str, source_refs: list[str]) -> ArtifactRecord:
        ident = str(uuid4())
        directory = self.paths.artifact_root() / hashlib.sha256(goal_id.encode()).hexdigest()
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = directory / (ident + (".patch" if kind == "code-diff" else ".md"))
        path.write_bytes(content)
        path.chmod(0o600)
        record = ArtifactRecord(artifact_id=ident, goal_id=goal_id, run_id=run_id, path=path,
                                sha256=hashlib.sha256(content).hexdigest(), kind=kind, source_refs=source_refs, validation={})
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO artifacts(artifact_id,goal_id,run_id,path,sha256,kind,source_refs_json,validation_json,created_at) "
                               "VALUES (?,?,?,?,?,?,?,?,?)", (ident, goal_id, run_id, str(path), record.sha256, kind,
                                                             encode(source_refs), "{}", self.store.clock.now().isoformat()))
        return record

    def get(self, artifact_id: str, context) -> ArtifactRecord:
        with self.store.transaction() as connection:
            row = connection.execute("SELECT * FROM artifacts WHERE artifact_id=?", (artifact_id,)).fetchone()
        if row is None or row["goal_id"] != context.goal_id:
            raise PermissionError("Artifact belongs to another goal")
        path = Path(row["path"]).resolve()
        if not path.is_relative_to(self.paths.artifact_root().resolve()):
            raise ValueError("Artifact path escapes owned storage")
        if hashlib.sha256(path.read_bytes()).hexdigest() != row["sha256"]:
            raise ValueError("Artifact changed after registration")
        return ArtifactRecord(artifact_id=row["artifact_id"], goal_id=row["goal_id"], run_id=row["run_id"], path=path,
                              sha256=row["sha256"], kind=row["kind"], source_refs=json.loads(row["source_refs_json"]),
                              validation=json.loads(row["validation_json"]))
