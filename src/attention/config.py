"""Path selection is pure; explicit runtime services create directories."""
from pathlib import Path

from pydantic import Field

from attention.contracts import Record


class RuntimePaths(Record):
    root_dir: Path = Field(default_factory=lambda: Path.home() / ".attention")

    def database_path(self) -> Path:
        return self.root_dir / "runtime" / "runtime.sqlite3"

    def workspace_root(self) -> Path:
        return self.root_dir / "workspaces"

    def artifact_root(self) -> Path:
        return self.root_dir / "artifacts"
