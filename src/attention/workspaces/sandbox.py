"""macOS seatbelt sandbox for explicitly scoped local commands; no ambient model credentials."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import platform
import signal
import sys
import subprocess


class MacSandbox:
    def available(self) -> bool:
        return platform.system() == "Darwin" and Path("/usr/bin/sandbox-exec").is_file()

    def profile(self, executable: Path, cwd: Path, temporary: Path) -> str:
        runtime_roots = {Path(sys.executable).resolve().parent.parent, Path(sys.prefix).resolve()}
        # Inspect only the trusted Host Python, never an agent-selected binary that could name private dylib roots.
        if Path("/usr/bin/otool").is_file():
            linked = subprocess.run(["/usr/bin/otool", "-L", str(Path(sys.executable).resolve())],
                                    capture_output=True, text=True, timeout=5, check=False)
            for line in linked.stdout.splitlines()[1:]:
                library = line.strip().split(" (", 1)[0]
                if library.startswith("/"):
                    runtime_roots.update({Path(library).parent, Path(library).resolve().parent})
        roots = [Path("/System"), Path("/usr"), Path("/Library"), cwd, temporary, *runtime_roots]
        read_rules = " ".join("(subpath " + json.dumps(str(root)) + ")" for root in roots)
        programs = [executable]
        # A python.org (framework) Python re-launches itself through its Python.app stub; allow exactly that stub.
        stub = Path(sys.base_prefix).resolve() / "Resources/Python.app/Contents/MacOS/Python"
        if stub.is_file() and executable.is_relative_to(Path(sys.base_prefix).resolve()):
            programs.append(stub)
        exec_rules = " ".join("(literal " + json.dumps(str(program)) + ")" for program in programs)
        return ("(version 1)\n(deny default)\n"
                "(allow process-exec " + exec_rules + ")\n"
                "(allow sysctl-read)\n(allow file-read-metadata)\n"
                "(allow file-read* " + read_rules + " (literal \"/\") (literal \"/dev/null\") (literal \"/dev/urandom\") (literal \"/dev/random\"))\n"
                "(deny file-read* (subpath \"/Library/Keychains\"))\n"
                "(allow file-write* (subpath " + json.dumps(str(cwd)) + ") (subpath " + json.dumps(str(temporary)) + ") (literal \"/dev/null\"))\n"
                "(allow signal (target self))\n(deny network*)\n")

    async def execute(self, argv: list[str], cwd: Path, timeout_seconds: int, on_started=None) -> dict:
        if not self.available():
            return {"status": "blocked", "returncode": 126, "stdout": "", "stderr": "Local command sandbox is unavailable"}
        if not argv or timeout_seconds <= 0:
            raise ValueError("Command and positive timeout are required")
        workspace = cwd.resolve()
        temporary = workspace / ".tmp"
        temporary.mkdir(exist_ok=True, mode=0o700)
        executable = Path(argv[0]).resolve()
        policy = self.profile(executable, workspace, temporary)
        env = {"PATH": "/usr/bin:/bin", "HOME": str(workspace), "TMPDIR": str(temporary),
               "LANG": "en_US.UTF-8", "PYTHONNOUSERSITE": "1"}
        process = await asyncio.create_subprocess_exec("/usr/bin/sandbox-exec", "-p", policy, str(executable), *argv[1:],
                                                      cwd=workspace, env=env, stdout=asyncio.subprocess.PIPE,
                                                      stderr=asyncio.subprocess.PIPE, start_new_session=True)
        if on_started:
            try:
                on_started(process.pid)
            except BaseException:
                if process.returncode is None:
                    process.kill()
                await process.wait()
                raise
        limit, exceeded = 1048576, False
        async def drain(reader):
            nonlocal exceeded
            output, total = bytearray(), 0
            while True:
                chunk = await reader.read(8192)
                if not chunk:
                    return bytes(output)
                total += len(chunk)
                output.extend(chunk[:max(0, limit - len(output))])
                if total > limit and not exceeded:
                    exceeded = True
                    if process.returncode is None:
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
        output = asyncio.create_task(drain(process.stdout))
        errors = asyncio.create_task(drain(process.stderr))
        status = None
        try:
            await asyncio.wait_for(process.wait(), timeout=timeout_seconds)
        except (asyncio.TimeoutError, asyncio.CancelledError) as error:
            status = "timed_out" if isinstance(error, asyncio.TimeoutError) else "cancelled"
            if process.returncode is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            await process.wait()
        finally:
            stdout, stderr = await asyncio.gather(output, errors)
        return {"status": status or ("output_limit" if exceeded else "success" if process.returncode == 0 else "failed"),
                "returncode": process.returncode, "stdout": stdout.decode(errors="replace"), "stderr": stderr.decode(errors="replace"),
                "output_truncated": exceeded}


class CommandRunner:
    def __init__(self, policy, workspace_manager):
        self.policy, self.workspace_manager = policy, workspace_manager
        self.sandbox = MacSandbox()
        self.jobs = {}
        self.process_registry = None

    async def stop(self, run_id):
        job = self.jobs.get(run_id)
        if job and job is not asyncio.current_task():
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)

    async def execute(self, context, argv: list[str], cwd: Path, timeout_seconds: int) -> dict:
        check = self.policy.check(context, "run_command", {"cwd": str(cwd)})
        if check.verdict != "allow":
            return {"status": "denied", "returncode": 126, "stdout": "", "stderr": check.reason}
        if context.run_id in self.jobs:
            raise PermissionError("A command is already active for this worker Run")
        self.jobs[context.run_id] = asyncio.current_task()
        try:
            callback = (lambda pid: self.process_registry.register(context.run_id, "command", pid)) if self.process_registry else None
            return await self.sandbox.execute(argv, cwd, min(timeout_seconds, 1800), on_started=callback)
        finally:
            if self.process_registry:
                await self.process_registry.stop_run(context.run_id, kind="command")
            self.jobs.pop(context.run_id, None)
