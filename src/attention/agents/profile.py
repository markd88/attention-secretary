"""Explicit connection selection, separate from task material and CLI behavior settings."""
import os
import json
import stat
from pathlib import Path

from attention.contracts import ConnectionProfile
from attention.diagnostics import diagnose

CONNECTION_ENV = {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN"}


class ProfileResolver:
    def inspect(self, cli_path: Path) -> dict:
        return diagnose(cli_path).model_dump(mode="json")

    def load_file(self, path: Path, actor) -> ConnectionProfile:
        path = Path(path).expanduser()
        if not path.is_absolute() or any(part.is_symlink() for part in (path, *path.parents)):
            raise ValueError("Connection profile must be an absolute private regular file")
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > 65536:
            raise ValueError("Connection profile must be owner-private and bounded")
        return self.resolve(json.loads(path.read_text()), actor)

    def resolve(self, selection: dict, actor) -> ConnectionProfile:
        if actor.kind != "user":
            raise PermissionError("Connection selection belongs to the user")
        if set(selection) - {"profile_id", "cli_path", "model", "env"}:
            raise ValueError("Unrecognized connection selection")
        environment = selection.get("env", {})
        if set(environment) - CONNECTION_ENV:
            raise ValueError("Only selected connection environment may be inherited")
        binary = Path(selection["cli_path"]).resolve()
        if not binary.is_file() or not os.access(binary, os.X_OK):
            raise ValueError("Selected CLI executable is unavailable")
        return ConnectionProfile(profile_id=selection.get("profile_id", "current"), cli_path=binary,
                                 model=selection.get("model"), host_env=environment)
