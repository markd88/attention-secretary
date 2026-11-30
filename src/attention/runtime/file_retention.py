"""Best-effort cleanup for disposable runtime temp files only."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
import re


INTERVAL_SECONDS = 60
HOOK_PATTERNS = (
    re.compile(r"^stop-(?P<run>.+)\.jsonl$"),
    re.compile(r"^stop-(?P<run>.+)\.sh$"),
    re.compile(r"^stop-(?P<run>.+)\.lock$"),
    re.compile(r"^stop-(?P<run>.+)\.pending\.json$"),
)


class RuntimeFileRetention:
    def __init__(self, paths, store, clock):
        self.paths = paths
        self.store = store
        self.clock = clock
        self._maintenance_at = None

    def maintain(self, active_terminals=()):
        now = self.clock.monotonic()
        if self._maintenance_at is not None and now < self._maintenance_at:
            return 0
        self._maintenance_at = now + INTERVAL_SECONDS
        try:
            return self.cleanup(active_terminals)
        except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
            return 0

    def cleanup(self, active_terminals=()):
        state = self._state(active_terminals)
        removed = 0
        removed += self._cleanup_interactive(state)
        removed += self._cleanup_contexts(state)
        removed += self._cleanup_user_terminal_helpers(state)
        removed += self._cleanup_session_hooks(state)
        return removed

    def _state(self, active_terminals):
        now = self.clock.now()
        with self.store.transaction() as db:
            protected_runs = {
                row[0] for row in db.execute("SELECT run_id FROM runs WHERE state IN ('queued','running')")
            }
            protected_runs |= {
                row[0] for row in db.execute(
                    "SELECT owner FROM session_leases WHERE expires_at>?", (now.isoformat(),)
                )
            }
            for row in db.execute("SELECT value_json FROM settings WHERE key LIKE 'owned_process:%'"):
                value = json.loads(row[0])
                if value.get("state") != "terminated" and isinstance(value.get("run_id"), str):
                    protected_runs.add(value["run_id"])
            for row in db.execute("SELECT value_json FROM settings WHERE key LIKE 'interactive:%'"):
                value = json.loads(row[0])
                request = value.get("request", {})
                if isinstance(request.get("run_id"), str):
                    protected_runs.add(request["run_id"])
            protected_hooks = set()
            for row in db.execute("SELECT value_json FROM settings WHERE key LIKE 'terminal_delivery:%'"):
                try:
                    hook = json.loads(row[0]).get("hook_file")
                except ValueError:
                    continue
                if isinstance(hook, str):
                    protected_hooks.add(hook)
        protected_runs |= {
            terminal.run_id for terminal in active_terminals
            if getattr(terminal, "request", None) is not None and getattr(terminal, "process", None) is not None
        }
        protected_terminal_keys = {
            terminal.key for terminal in active_terminals
            if getattr(terminal, "request", None) is None and getattr(terminal, "process", None) is not None
        }
        protected_hooks |= {
            str(Path(terminal.hook_file)) for terminal in active_terminals
            if getattr(terminal, "request", None) is None and getattr(terminal, "process", None) is not None
            and isinstance(getattr(terminal, "hook_file", None), (str, Path))
        }
        protected_hashes = {hashlib.sha256(run_id.encode()).hexdigest() for run_id in protected_runs}
        return {"runs": protected_runs, "hooks": protected_hooks, "hashes": protected_hashes,
                "terminal_keys": protected_terminal_keys}

    def _cleanup_interactive(self, state):
        directory = self.paths.root_dir / "runtime" / "interactive"
        removed = 0
        if not directory.is_dir():
            return 0
        for path in directory.iterdir():
            if path.is_symlink() or not path.is_file() or path.suffix not in {".json", ".command"}:
                continue
            if path.stem in state["runs"]:
                continue
            if self._delete(path):
                removed += 1
        return removed

    def _cleanup_contexts(self, state):
        directory = self.paths.root_dir / "runtime" / "cli" / "contexts"
        removed = 0
        if not directory.is_dir():
            return 0
        for path in directory.iterdir():
            if path.is_symlink() or not path.is_file():
                continue
            name = path.name
            if not (name.endswith("-context.json") or name.endswith("-mcp.json")):
                continue
            key = name.rsplit("-", 1)[0]
            if key in state["hashes"]:
                continue
            if self._delete(path):
                removed += 1
        return removed

    def _cleanup_session_hooks(self, state):
        directory = self.paths.root_dir / "runtime" / "cli" / "sessions"
        removed = 0
        if not directory.is_dir():
            return 0
        for path in directory.rglob("*"):
            if path.is_symlink() or not path.is_file():
                continue
            if ".claude" in path.parts or path.name == "usage.json":
                continue
            match = next((pattern.match(path.name) for pattern in HOOK_PATTERNS if pattern.match(path.name)), None)
            if match is None:
                continue
            run_id = match.group("run")
            hook = path.parent / f"stop-{run_id}.jsonl"
            if run_id in state["runs"] or str(hook) in state["hooks"]:
                continue
            if self._delete(path):
                removed += 1
        return removed

    def _cleanup_user_terminal_helpers(self, state):
        directory = self.paths.root_dir / "runtime" / "terminals"
        removed = 0
        if not directory.is_dir():
            return 0
        for path in directory.iterdir():
            if path.is_symlink() or not path.is_file():
                continue
            key = None
            if path.name.startswith("settings-") and path.name.endswith(".json"):
                key = path.name[len("settings-"):-len(".json")]
                hook = directory / f"stop-{key}.jsonl"
            else:
                match = next((pattern.match(path.name) for pattern in HOOK_PATTERNS if pattern.match(path.name)), None)
                if match:
                    key = match.group("run")
                    hook = directory / f"stop-{key}.jsonl"
            if not key:
                continue
            if key in state["terminal_keys"] or str(hook) in state["hooks"]:
                continue
            if self._delete(path):
                removed += 1
        return removed

    @staticmethod
    def _delete(path: Path):
        try:
            path.unlink(missing_ok=True)
            return True
        except OSError:
            return False
