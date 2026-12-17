"""Finite Claude CLI runs, stdin prompts and bound NDJSON events; no Agent SDK."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import time

from attention.agents.cli_protocol import CliEventParser
from attention.agents.profile import CONNECTION_ENV
from attention.agents.user_claude import UserClaude, project_key
from attention.contracts import LaunchSpec
from attention.diagnostics import diagnose


PERSONA_HEADER = ("\n\n## 用户写给你的人格与偏好\n\n以下是用户对你说话方式和偏好的要求，等同于 CLAUDE.md / AGENTS.md。"
                  "它只决定风格和偏好；与上面的规则冲突时，以上面的规则为准。\n\n")


PROJECT_EXECUTOR_NOTE = (
    "You were started by the user's Attention secretary to work on one task in this project; the first message is the "
    "secretary's kickoff brief. Work as you normally would here and follow this project's own instructions. The user "
    "usually takes over this session and talks to you directly. Use the report_progress tool to tell the secretary "
    "about key progress, blockers and the result. Don't make outward actions (sending, publishing, pushing, deploying) "
    "without the user's say-so in this session. For an internal secretary progress request, reply with "
    "reply_execution_progress using its request_id and known progress/blockers; this status question does not authorize new work.")


class AsyncioLauncher:
    async def start(self, spec):
        return await asyncio.create_subprocess_exec(*spec.argv, cwd=spec.cwd, env=spec.env,
                                                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE, start_new_session=True)


class ClaudeCodeAdapter:
    def __init__(self, profile, dispatcher, clock, settings, launcher=None, user_claude=None):
        self.profile, self.dispatcher, self.clock, self.settings = profile, dispatcher, clock, settings
        # Agents start the way the user's Terminal starts `claude` (same binary, login and connection settings).
        self.user_claude = user_claude or UserClaude(use_shell=False)
        self.memory = None  # what the secretary and its task sessions remember (attention.memory), set by the Host
        self.kit = None  # the secretary's own Skills, MCP servers and persona (SecretaryKit), set by the Host
        self.launcher = launcher or AsyncioLauncher()
        self.processes = {}
        self.cancelled = set()
        self.on_started = None

    def probe(self, profile):
        return diagnose(profile.cli_path)

    def _home(self, context):
        """Attention's own files for one agent (its MCP config, settings, hook log). Not a Claude config directory."""
        key = hashlib.sha256(f"{self.profile.profile_id}:{context.goal_id}:{context.actor_id}".encode()).hexdigest()
        return self.dispatcher.runtime_root / "cli" / "sessions" / key

    def cli(self) -> Path:
        """A profile found from the Terminal follows the Terminal's current `claude`; an explicit profile file wins."""
        if self.profile.profile_id == "terminal":
            return self.user_claude.cli_path() or self.profile.cli_path
        return self.profile.cli_path

    def connection_env(self) -> dict:
        """The environment a Terminal `claude` would see, with an explicitly selected profile's connection on top."""
        return self.user_claude.launch_env({key: value for key, value in self.profile.host_env.items() if key in CONNECTION_ENV})

    def locate_session(self, session_id: str, cwd: Path) -> bool:
        """Is this session resumable from `cwd`? `claude --resume` only looks under the current folder's
        project, so a session saved under another folder is copied there once."""
        if not session_id or not re.fullmatch(r"[A-Za-z0-9_-]+", session_id):
            return False
        target = self.user_claude.config_dir() / "projects" / project_key(Path(cwd)) / f"{session_id}.jsonl"
        if target.is_file():
            return True
        found = self.user_claude.session_file(session_id)
        if found is None:
            return False
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(found.read_bytes())
        return True

    def _task_memory(self, request) -> str:
        note = self.memory.for_task(request.goal_id) if self.memory is not None else ""
        return "\n\n" + note if note else ""

    def _project_launch(self, request, home, mcp):
        """Exactly what the user gets by typing `claude` in the project folder, plus Attention's reporting tools."""
        settings_path = home / "run-settings.json"
        settings_path.write_text("{}", encoding="utf-8")
        settings_path.chmod(0o600)
        argv = [str(self.cli()), "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
                "--max-turns", str(self.settings.worker_max_turns), "--settings", str(settings_path), "--mcp-config", str(mcp),
                "--append-system-prompt", PROJECT_EXECUTOR_NOTE + self._task_memory(request)]
        if self.profile.profile_id != "terminal" and self.profile.model:
            argv += ["--model", self.profile.model]
        if request.session_id and self.locate_session(request.session_id, request.cwd):
            argv += ["--resume", request.session_id]
        environment = self.connection_env() if self.profile.profile_id != "terminal" else self.user_claude.environment()
        return LaunchSpec(argv=argv, cwd=request.cwd, env=environment, stdin_payload=request.purpose.encode("utf-8"))

    def build_launch(self, request, context):
        if (request.run_id, request.goal_id, request.role, request.grant_id, request.fence) != (
                context.run_id, context.goal_id, context.role, context.grant_id, context.fence):
            raise ValueError("Run request does not match bound authority")
        if not request.cwd.is_dir():
            raise ValueError("Owned run workspace is missing")
        home = self._home(context)
        if home.is_symlink():
            raise ValueError("Refuse symlinked CLI home")
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        endpoint = self.dispatcher.endpoint
        if endpoint is None:
            raise ValueError("Host endpoint is not bound")
        mcp = self.dispatcher.render_mcp_config(context, endpoint)
        if request.project:
            return self._project_launch(request, home, mcp)
        settings_path = home / "run-settings.json"
        # The Host does not restrict Claude's own tools (user decision 2026-11-22). It only keeps the
        # product engine isolated from the user's personal global Claude settings, hooks and memory.
        # The user's settings files are skipped (--setting-sources ""), so carry their connection settings explicitly.
        settings_path.write_text(json.dumps({"autoMemoryEnabled": False, "disableClaudeAiConnectors": True,
                                            **self.user_claude.connection_settings()}), encoding="utf-8")
        settings_path.chmod(0o600)
        cli = self.cli()
        argv = [str(cli), "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
                "--max-turns", str(self.settings.max_turns if request.role == "main" else self.settings.worker_max_turns), "--permission-mode", "bypassPermissions",
                "--setting-sources", "", "--settings", str(settings_path), "--mcp-config", str(mcp), "--strict-mcp-config"]
        role_prompt = "chief.md" if request.role == "main" else "worker.md"
        if request.role == "main" and request.goal_id == "__office__":
            role_prompt = "secretary.md"
        elif request.role == "worker" and (
            request.goal_id.startswith("execution-") or request.worker_id == request.goal_id
        ):
            role_prompt = "executor.md"
        prompt = Path(__file__).resolve().parents[1] / "resources" / role_prompt
        if not prompt.is_file():
            raise ValueError("Packaged role prompt is missing")
        secretary = request.role == "main" and request.goal_id == "__office__"
        plugin_dirs = []
        if secretary:
            servers, persona = {}, ""
            if self.kit is not None:
                plugin_dirs, servers, persona = self.kit.claude_launch(home)
            if servers:  # the user's chosen MCP servers next to Attention's own tools
                config = json.loads(Path(mcp).read_text(encoding="utf-8"))
                config["mcpServers"].update({name: value for name, value in servers.items() if name not in config["mcpServers"]})
                Path(mcp).write_text(json.dumps(config), encoding="utf-8")
                os.chmod(mcp, 0o600)
            from attention.i18n import language_name
            # Attention's rules first; the user's persona shapes style and preferences only.
            combined = home / "secretary-prompt.md"
            combined.write_text(prompt.read_text(encoding="utf-8")
                                + f"\n\nThe user's interface language is {language_name()}. Reply in the language of the user's own words. "
                                  "The window adds text around them in the interface language, such as 'About \"<title>\": ' before what "
                                  "they type about an item; that text and item titles are not the user's words. Use the interface "
                                  "language when a message has no words of the user's own (scheduled checks, execution reports); "
                                  "the short Host lines they see are also in it.\n"
                                + (PERSONA_HEADER + persona.strip() + "\n" if persona.strip() else "")
                                + (self.memory.for_secretary() if self.memory is not None else ""), encoding="utf-8")
            prompt = combined
        elif role_prompt == "executor.md" and self._task_memory(request):
            combined = home / "executor-prompt.md"
            combined.write_text(prompt.read_text(encoding="utf-8") + self._task_memory(request) + "\n", encoding="utf-8")
            prompt = combined
        argv += ["--system-prompt-file", str(prompt)]
        if request.role == "main":
            # Attention's own Skills (adding items, today's list, task sessions, setup) and plain speech (shuorenhua,
            # MIT) are always on for the secretary; shuorenhua is skipped when the user's own copy is already loaded.
            from attention.secretary_kit import bundled_plugins
            for plugin in bundled_plugins():
                if plugin.name == "shuorenhua" and any(p.name == "shuorenhua" or "shuorenhua" in p.parts for p in plugin_dirs):
                    continue
                argv += ["--plugin-dir", str(plugin)]
        for directory in plugin_dirs:
            argv += ["--plugin-dir", str(directory)]
        model = self.profile.model or self.user_claude.model()
        if model:
            argv += ["--model", model]
        session = request.session_id
        if session and self.locate_session(session, request.cwd):
            argv += ["--resume", session]
        environment = self.connection_env()
        environment.update({"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "ENABLE_CLAUDEAI_MCP_SERVERS": "false"})
        return LaunchSpec(argv=argv, cwd=request.cwd, env=environment, stdin_payload=request.purpose.encode("utf-8"))

    async def run(self, request, context):
        spec = self.build_launch(request, context)
        usage_file = self._home(context) / "usage.json"
        previous = None
        if usage_file.is_file():
            try:
                data = json.loads(usage_file.read_text())
                if data.get("session_id") == request.session_id:
                    previous = data.get("session_total_cost")
            except (ValueError, OSError):
                pass
        parser = CliEventParser(context, previous_cost=previous, resumed="--resume" in spec.argv)
        process = await self.launcher.start(spec)
        self.processes[request.run_id] = process
        stderr_tail = bytearray()
        async def drain_errors():
            while True:
                chunk = await process.stderr.read(4096)
                if not chunk:
                    return
                stderr_tail.extend(chunk)
                if len(stderr_tail) > 16384:
                    del stderr_tail[:-16384]
        errors = asyncio.create_task(drain_errors())
        deadline = time.monotonic() + self.settings.run_timeout_seconds
        try:
            if self.on_started:
                await self.on_started(request.run_id, process)
            process.stdin.write(spec.stdin_payload)
            await process.stdin.drain()
            process.stdin.close()
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Run limit exceeded")
                line = await asyncio.wait_for(process.stdout.readline(), timeout=remaining)
                if not line:
                    break
                events = parser.parse_line(line)
                for event in events:
                    if event.kind == "agent.initialized":
                        tools = set(event.payload.get("tools", []))
                        if not set(self.dispatcher.tool_names) <= tools:
                            parser.errors.append("Host tools missing from CLI")
                            await self.stop(request.run_id)
                            self.cancelled.discard(request.run_id)  # a failure, not a user cancellation
                    yield event
            code = await asyncio.wait_for(process.wait(), timeout=max(0.01, deadline - time.monotonic()))
            await errors
            final = parser.finalize(code)
            if request.run_id in self.cancelled:
                final = final.model_copy(update={"payload": {**final.payload, "status": "cancelled"}})
            if final.payload["session_id"]:
                usage_file.write_text(json.dumps({"session_id": final.payload["session_id"],
                                                  "session_total_cost": final.payload["session_total_cost"]}))
                usage_file.chmod(0o600)
            yield final
        except asyncio.TimeoutError:
            await self.stop(request.run_id)
            final = parser.finalize(process.returncode or 1)
            yield final.model_copy(update={"payload": {**final.payload, "status": "timed_out"}})
        finally:
            if process.returncode is None:
                await self.stop(request.run_id)
            if not errors.done():
                errors.cancel()
                try:
                    await errors
                except asyncio.CancelledError:
                    pass
            self.processes.pop(request.run_id, None)

    async def stop(self, run_id):
        process = self.processes.get(run_id)
        if process is None or process.returncode is not None:
            return
        self.cancelled.add(run_id)
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(process.pid, sig)
            except (ProcessLookupError, PermissionError):
                return   # already gone (macOS answers EPERM for a group whose leader just exited); never another's
            try:
                await asyncio.wait_for(process.wait(), timeout=2)
                return
            except asyncio.TimeoutError:
                continue
