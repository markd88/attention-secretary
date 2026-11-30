"""Host-owned worker IO. Files are opened relative to granted directory descriptors."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import stat
from uuid import uuid4

from attention.workspaces.sandbox import CommandRunner

MAX_FILE = 4 * 1024 * 1024


class WorkerTools:
    def __init__(self, policy, store, paths):
        self.policy, self.store, self.paths = policy, store, paths
        self.commands = CommandRunner(policy, None)
        from attention.runtime.processes import ProcessRegistry
        self.commands.process_registry = ProcessRegistry(store)

    @contextmanager
    def _parent(self, context, path, write=False):
        action = "write_file" if write else "read_file"
        if context.role != "worker" or self.policy.check(context, action, {"path": path}).verdict != "allow":
            raise PermissionError("File action is outside the current worker scope")
        target = Path(path)
        if not target.is_absolute() or ".." in target.parts:
            raise ValueError("File paths must be absolute and not traverse parents")
        with self.store.transaction() as connection:
            grant = connection.execute("SELECT scope_json FROM task_grants WHERE grant_id=?", (context.grant_id,)).fetchone()
            run = connection.execute("SELECT cwd FROM runs WHERE run_id=?", (context.run_id,)).fetchone()
        if write and (not run[0] or not target.is_relative_to(Path(run[0]))):
            raise PermissionError("Worker writes must stay in its registered workspace")
        roots = [Path(root).resolve() for root in json.loads(grant[0])["write_roots" if write else "read_roots"]]
        root = next((root for root in roots if target.is_relative_to(root)), None)
        if root is None:
            raise PermissionError("No matching file root")
        relative = target.relative_to(root)
        if not relative.parts:
            raise ValueError("File name required")
        descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for name in relative.parts[:-1]:
                if write:
                    try:
                        os.mkdir(name, mode=0o700, dir_fd=descriptor)
                    except FileExistsError:
                        pass
                child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = child
            yield descriptor, relative.name
        finally:
            os.close(descriptor)

    def read_file(self, context, path):
        with self._parent(context, path) as (parent, name):
            descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent)
            with os.fdopen(descriptor, "rb") as file:
                if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                    raise ValueError("Only regular files are readable")
                body = file.read(MAX_FILE + 1)
        if len(body) > MAX_FILE:
            raise ValueError("File exceeds 4 MiB; not truncated")
        return body.decode("utf-8")

    def write_file(self, context, path, content):
        if not isinstance(content, str) or len(content.encode()) > MAX_FILE:
            raise ValueError("File content exceeds 4 MiB or is not text")
        body = content.encode()
        with self._parent(context, path, write=True) as (parent, name):
            mode = 0o600
            try:
                previous = os.stat(name, dir_fd=parent, follow_symlinks=False)
                if not stat.S_ISREG(previous.st_mode):
                    raise ValueError("Cannot replace a symlink or non-regular file")
                mode = previous.st_mode & 0o777
            except FileNotFoundError:
                pass
            temporary = ".write-" + uuid4().hex
            descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=parent)
            try:
                with os.fdopen(descriptor, "wb") as file:
                    file.write(body)
                    os.fchmod(file.fileno(), mode)
                    file.flush()
                    os.fsync(file.fileno())
                os.replace(temporary, name, src_dir_fd=parent, dst_dir_fd=parent)
            finally:
                try:
                    os.unlink(temporary, dir_fd=parent)
                except FileNotFoundError:
                    pass
        return {"saved": True, "sha256": hashlib.sha256(body).hexdigest()}

    async def run_command(self, context, argv, cwd, timeout_seconds=300):
        with self.store.transaction() as connection:
            goal = json.loads(connection.execute("SELECT contract_json FROM goal_contracts WHERE goal_id=?", (context.goal_id,)).fetchone()[0])
            run = connection.execute("SELECT cwd FROM runs WHERE run_id=?", (context.run_id,)).fetchone()
        if context.role != "worker" or goal["task_kind"] != "code" or not run[0] or Path(cwd).resolve() != Path(run[0]).resolve():
            raise PermissionError("Commands require a code worker's registered workspace")
        if not isinstance(argv, list) or not all(isinstance(item, str) for item in argv) or not argv:
            raise ValueError("An explicit command argument array is required")
        return await self.commands.execute(context, argv, Path(cwd), timeout_seconds)
