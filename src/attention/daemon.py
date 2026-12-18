"""Independent, owner-registered loopback Host. Construction never starts inference."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import fcntl
import json
import logging
import os
from pathlib import Path
import plistlib
import secrets
import socket
import stat
import subprocess
import tempfile
import time
from urllib.parse import urlparse
from urllib.request import Request, build_opener, ProxyHandler
from uuid import uuid4

from attention.agents.claude_code import ClaudeCodeAdapter
from attention.agents.tool_bridge import HostToolDispatcher
from attention.api.routes import create_app
from attention.channel import service_label
from attention.contracts import ActorContext, RuntimeSettings
from attention.goals.decisions import DecisionService
from attention.goals.policy import Policy
from attention.research.artifacts import ArtifactStore
from attention.research.sources import SourceRegistry
from attention.runtime.quota import QuotaGate
from attention.runtime.store import RuntimeStore
from attention.runtime.supervisor import RunSupervisor, process_identity


class SystemClock:
    def now(self):
        return datetime.now(timezone.utc)

    def monotonic(self):
        return time.monotonic()


class UnconfiguredAdapter:
    processes = {}

    async def run(self, request, context):
        raise RuntimeError("Model execution is not configured and authorized")
        yield  # async-generator protocol, never reached

    async def stop(self, run_id):
        return None


def build_host(paths, settings, profile=None, *, user_claude=None):
    """user_claude: start agents the way the user's Terminal starts `claude`. Without an explicit connection profile,
    the Terminal's own `claude` and login are used (the normal case for anyone who has Claude Code working)."""
    from attention.business.ledger import TaskRecords
    from attention.goals.secretary import SecretaryCoordinator, SecretaryPolicy
    clock = SystemClock()
    store = RuntimeStore(paths.database_path(), clock)
    store.migrate()
    repo = TaskRecords(store, paths)
    with store.transaction() as connection:
        saved = connection.execute("SELECT value_json FROM settings WHERE key='runtime_settings'").fetchone()
        if saved:
            settings = RuntimeSettings.model_validate(json.loads(saved[0]))
        else:
            connection.execute("INSERT INTO settings(key,value_json) VALUES ('runtime_settings',?)", (settings.model_dump_json(),))
        connection.execute(
            "UPDATE settings SET value_json=? WHERE key='runtime_settings'", (settings.model_dump_json(),)
        )
        selected = connection.execute("SELECT value_json FROM settings WHERE key='engine_selection'").fetchone()
    if profile is None and selected:
        from attention.agents.profile import ProfileResolver
        selection = json.loads(selected[0])
        try:
            profile = ProfileResolver().load_file(
                Path(selection["path"]), ActorContext(kind="user", actor_id="persisted-connection-selection")
            )
        except (OSError, ValueError, PermissionError):
            profile = None
    if profile is None and user_claude is not None:
        from attention.contracts import ConnectionProfile
        profile = ConnectionProfile(profile_id="terminal", cli_path=user_claude.cli_path() or Path("/usr/bin/false"))
    policy = SecretaryPolicy(repo, store)
    dispatcher = HostToolDispatcher(policy, {})
    adapter = ClaudeCodeAdapter(profile, dispatcher, clock, settings, user_claude=user_claude) if profile else UnconfiguredAdapter()
    quota = QuotaGate(store, settings, clock)
    supervisor = RunSupervisor(store, repo, quota, policy, adapter, clock)
    sources, artifacts = SourceRegistry(store, paths), ArtifactStore(store, paths)
    host = SecretaryCoordinator(repo, store, policy, DecisionService(store), supervisor, artifacts, sources, adapter, clock)
    from attention import __version__, channel
    from attention.eventlog import EventLog
    host.events = store.events = EventLog(paths.root_dir / "logs")
    host.events.record("host_start", version=__version__, channel=channel.CHANNEL, tool=host._secretary_tool(),
                       pid=os.getpid())
    from attention.runtime.file_retention import RuntimeFileRetention
    host.runtime_files = RuntimeFileRetention(paths, store, clock)
    from attention.release import UpdateCheck
    host.updates = UpdateCheck(store, clock, root=paths.root_dir)
    from attention import i18n
    # Freeze the first-run choice too: otherwise its next launch would look like a pre-i18n Chinese install.
    i18n.save(store, i18n.load(store))
    try:
        host.memory.move_in()
        host.memory.take_persona()
    except Exception:   # noqa: BLE001 - older notes are nice to have; they never keep the service from starting
        logging.getLogger(__name__).exception("Could not move older notes into the memory files")
    if user_claude is not None:
        from attention.agents.preflight import CodexPreflight, Preflight, ToolPreflight
        host.preflight = ToolPreflight(Preflight(user_claude, paths.workspace_root(), clock=clock),
                                       CodexPreflight(user_claude, paths.workspace_root(), clock=clock),
                                       lambda: host.task_tool())
        from attention.secretary_kit import SecretaryKit
        host.kit = SecretaryKit(paths.root_dir, user_claude)
        if hasattr(adapter, "kit"):
            adapter.kit = host.kit
    return host


async def step(host, app):
    """One Host loop iteration: think only when the secretary is actually online; otherwise keep time."""
    from attention.lifecycle import stopped
    if stopped(host) or getattr(host.supervisor,"user_stopping",False):
        host.terminals.poll()
        return  # preserve data access, but no model/timer/retry work after explicit stop
    availability = getattr(host, "availability", None)
    updates = getattr(host, "updates", None)
    if availability is not None and availability.woke() and updates is not None:
        updates.nudge()   # the Mac just woke: catch up on a release published while it slept
    if updates is not None and updates.due():
        await asyncio.to_thread(updates.run)  # once a day, or a few hours after the last one on start or wake
    profile = getattr(host.adapter, "profile", None)
    enabled = bool(getattr(app.state, "model_execution_enabled", False))
    online = enabled and profile is not None and not isinstance(host.adapter, UnconfiguredAdapter)
    if online and availability is not None:
        env = await asyncio.to_thread(host.adapter.connection_env) if hasattr(host.adapter, "connection_env") else None
        await asyncio.to_thread(availability.check_network, profile, env)
        online = availability.can_work()
    if availability is not None:
        shown = availability.state(profile is not None, enabled)
        # Not shown anywhere any more (the badge only says what needs the user): kept for the diagnostic log, so a
        # report can tell when the network really was down.
        if shown["reason"] != getattr(host, "_shown_offline", None):
            host._shown_offline = shown["reason"]
            from attention.eventlog import of
            of(host).record("availability", online=shown["online"], reason=shown["reason"],
                            network_ok=availability.network_ok, failures=availability.network_failures)
    from attention.runtime.secretary_status import track
    if online:
        await host.tick()
        track(host, enabled)
        return
    # Not starting the secretary now (no network, no tool): its terminal isn't missing. Work waiting for it still is
    # owed (secretary_status.account), so a long outage with messages waiting does show.
    host.secretary_missing_since = None
    track(host, enabled)
    from attention.agents.connections import drain_local_reports
    drain_local_reports(host)
    host.followups.enqueue_due()
    host.terminals.poll()
    host.inspection_schedule.clock=host.clock
    host.inspection_schedule.enqueue_due()
    host.timers.enqueue_due()
    await host.supervisor.reconcile()
    host.progress_requests.maintain()
    if getattr(host, "runtime_files", None) is not None:
        host.runtime_files.maintain(getattr(host.terminals, "terminals", {}).values())


def validate_origin(origin: str) -> str:
    parsed = urlparse(origin)
    if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port or parsed.username or parsed.password
            or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
        raise ValueError("Endpoint must be a plain loopback origin")
    return origin.rstrip("/")


def read_endpoint(path: Path) -> dict:
    if any(part.is_symlink() for part in (path, *path.parents)):
        # macOS /var and /tmp aliases are permitted only after callers resolve their root.
        raise ValueError("Endpoint path must not contain a symlink")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > 16384:
        raise ValueError("Endpoint descriptor is not owner-private")
    data = json.loads(path.read_text())
    data["origin"] = validate_origin(data["origin"])
    if (not isinstance(data.get("boot_id"), str) or not data["boot_id"]
            or not isinstance(data.get("ui_capability"), str) or len(data["ui_capability"]) < 32
            or type(data.get("pid")) is not int or data["pid"] <= 0
            or not isinstance(data.get("process_identity"), str) or not data["process_identity"]):
        raise ValueError("Incomplete endpoint identity")
    return data


def _atomic_json(path, value):
    if path.is_symlink():
        raise ValueError("Refuse symlinked service descriptor")
    descriptor, staging = tempfile.mkstemp(prefix=".endpoint-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w") as file:
            json.dump(value, file)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(staging, 0o600)
        os.replace(staging, path)
    finally:
        if os.path.exists(staging):
            os.unlink(staging)


def _request(data, path, body=None,timeout=5):
    request = Request(data["origin"] + path, method="GET" if body is None else "POST",
                      data=None if body is None else json.dumps(body).encode(),
                      headers={"Authorization": "Bearer " + data["ui_capability"], "Origin": data["origin"], "Content-Type": "application/json"})
    # Never send local capabilities through a user/global HTTP proxy.
    with build_opener(ProxyHandler({})).open(request, timeout=timeout) as response:
        return json.loads(response.read(16384))


def stop_confirmed(paths,timeout=20):
    """Stop the exact descriptor instance, or prove no service/owned process is alive."""
    endpoint=paths.root_dir.resolve()/"runtime/endpoint.json"
    if endpoint.exists() or endpoint.is_symlink():
        data=read_endpoint(endpoint)
        if process_identity(data["pid"])==data["process_identity"]:
            stop(paths)
            deadline=time.monotonic()+timeout
            while time.monotonic()<deadline and process_identity(data["pid"])==data["process_identity"]:
                try:os.waitpid(data["pid"],os.WNOHANG)
                except ChildProcessError:pass
                time.sleep(.05)
            if process_identity(data["pid"])==data["process_identity"]:raise ValueError("Host shutdown not confirmed")
        # A stale descriptor is not deleted; never mistake a replacement Host for the old one.
        if endpoint.exists() and read_endpoint(endpoint)["boot_id"]!=data["boot_id"]:raise ValueError("Host identity changed during stop")
    lock_path=paths.root_dir.resolve()/"runtime/service.lock"
    if lock_path.exists() or lock_path.is_symlink():
        if lock_path.is_symlink():raise ValueError("Invalid service lock")
        fd=os.open(lock_path,os.O_RDWR|os.O_NOFOLLOW)
        try:
            info=os.fstat(fd)
            if info.st_uid!=os.getuid() or not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:raise ValueError("Invalid service lock")
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            database=paths.database_path()
            if database.exists():
                import sqlite3
                if database.is_symlink():raise ValueError("Invalid runtime database")
                with sqlite3.connect(database.as_uri()+"?mode=ro",uri=True) as db:
                    for (text,) in db.execute("SELECT value_json FROM settings WHERE key LIKE 'owned_process:%'"):
                        value=json.loads(text)
                        if value.get("state")!="terminated" and process_identity(value["pid"])==value["process_identity"]:
                            raise ValueError("Owned process stop is unconfirmed")
        finally:os.close(fd)
    return {"status":"stopped","confirmed":True}


def stop(paths):
    path = paths.root_dir.resolve() / "runtime/endpoint.json"
    data = read_endpoint(path)
    if process_identity(data["pid"]) != data["process_identity"]:
        raise ValueError("Service process identity no longer matches")
    identity = _request(data, "/v1/identity")
    if identity.get("boot_id") != data["boot_id"] or identity.get("pid") != data["pid"]:
        raise ValueError("Port belongs to another service instance")
    return _request(data, "/v1/control", {"action": "stop"},timeout=30)


async def serve(paths, settings, profile=None, *, host=None, enable_model=False):
    import uvicorn
    root = paths.root_dir
    if root.is_symlink() or (root / "runtime").is_symlink():
        raise ValueError("Service control directory must not be symlinked")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    runtime = root / "runtime"
    runtime.mkdir(exist_ok=True, mode=0o700)
    os.chmod(runtime, 0o700)
    lock_path = runtime / "service.lock"
    if lock_path.is_symlink():
        raise ValueError("Refuse symlinked service lock")
    lock = lock_path.open("a+")
    os.chmod(lock_path, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        raise ValueError("An owned Host is already running")
    if host is None:
        from attention.agents.user_claude import UserClaude
        host = build_host(paths, settings, profile, user_claude=UserClaude())
    from attention.lifecycle import resume_after_update
    resume_after_update(host, paths.root_dir)   # an update paused the work; this is the new version starting
    from attention.business.deletion import delete_closed_leftovers
    delete_closed_leftovers(host)  # once: items cancelled or removed before items could be deleted for good
    app = create_app(host, paths, host.supervisor.quota.settings)
    boot_id = str(uuid4())
    app.state.boot_id = boot_id
    app.state.boot_started_at = host.clock.now().isoformat()
    with host.store.transaction() as connection:
        selected = connection.execute("SELECT value_json FROM settings WHERE key='engine_selection'").fetchone()
    app.state.model_execution_enabled = (
        enable_model or (profile is None and bool(selected and json.loads(selected[0]).get("enabled")))
    )
    shutdown = asyncio.Event()
    app.state.shutdown = shutdown
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(128)
    origin = "http://127.0.0.1:" + str(listener.getsockname()[1])
    app.state.auth.bind_origin(origin)
    endpoint_path = runtime / "endpoint.json"

    @asynccontextmanager
    async def lifespan(app):
        with host.store.transaction() as connection:
            # A new Host cannot inherit old in-memory MCP capabilities.
            connection.execute("UPDATE session_leases SET expires_at=?", (host.clock.now().isoformat(),))
        async def advance():
            while not shutdown.is_set():
                try:
                    await step(host, app)
                    with host.store.transaction() as connection:
                        connection.execute("DELETE FROM settings WHERE key='host_loop_error'")
                except Exception as error:
                    with host.store.transaction() as connection:
                        connection.execute(
                            "INSERT INTO settings VALUES ('host_loop_error',?) "
                            "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                            (json.dumps({"kind": type(error).__name__}),),
                        )
                try:
                    await asyncio.wait_for(shutdown.wait(), timeout=1)
                except asyncio.TimeoutError:
                    pass
        loop = asyncio.create_task(advance())
        _atomic_json(endpoint_path, {"origin": origin, "boot_id": boot_id, "ui_capability": app.state.auth.ui_token,
                                     "pid": os.getpid(), "process_identity": process_identity(os.getpid())})
        reporting_endpoint = runtime / "reporting-endpoint.json"
        _atomic_json(reporting_endpoint, {"origin": origin, "boot_id": boot_id})
        try:
            yield
        finally:
            shutdown.set()
            loop.cancel()
            await asyncio.gather(loop, return_exceptions=True)
            host.terminals.close_now()
            await host.supervisor.stop_all()
            try:
                if read_endpoint(endpoint_path)["boot_id"] == boot_id:
                    endpoint_path.unlink()
                    reporting_endpoint.unlink(missing_ok=True)
            except (OSError, ValueError):
                pass
            host.store.close()

    app.router.lifespan_context = lifespan
    # The window keeps terminal streams open; without a limit, stopping would wait for them forever (⌘Q or an update
    # stopping the service while the secretary's page is open).
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False, lifespan="on", timeout_graceful_shutdown=3))
    async def watch_shutdown():
        await shutdown.wait()
        server.should_exit = True
    watcher = asyncio.create_task(watch_shutdown())
    try:
        await server.serve(sockets=[listener])
    finally:
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)
        listener.close()
        lock.close()
        from attention.eventlog import of
        of(host).record("host_stop")
        of(host).close()
    return 0


def run(paths, settings, profile=None, enable_model=False):
    return asyncio.run(serve(paths, settings, profile, enable_model=enable_model))


LAUNCH_LABEL = service_label()  # ai.attention.host, or ai.attention.host.dev in the dev build


def launchd_plist(executable: Path, paths, profile_file: Path | None = None, enable_model=False) -> dict:
    arguments = [str(executable.resolve()), "serve", "--root-dir", str(paths.root_dir.resolve())]
    if profile_file is not None:
        arguments += ["--profile-file", str(profile_file.resolve())]
    if enable_model:
        arguments += ["--enable-model"]  # without a profile file, agents use the Terminal's own `claude` and login
    return {"Label": LAUNCH_LABEL, "ProgramArguments": arguments,
            "RunAtLoad": True, "KeepAlive": {"SuccessfulExit": False}, "ThrottleInterval": 30, "ProcessType": "Background",
            "EnvironmentVariables": {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_US.UTF-8"}}


def install(executable, paths, *, confirmed=False, profile_file=None, enable_model=False):
    if not confirmed:
        raise PermissionError("LaunchAgent installation requires explicit confirmation")
    target = Path.home() / f"Library/LaunchAgents/{LAUNCH_LABEL}.plist"
    if target.exists() or target.is_symlink():
        raise ValueError("Existing LaunchAgent is not overwritten; inspect it before updating")
    target.parent.mkdir(parents=True, exist_ok=True)
    body = plistlib.dumps(launchd_plist(executable, paths, profile_file, enable_model))
    with target.open("xb") as file:
        file.write(body)
    target.chmod(0o600)
    try:
        subprocess.run(["/bin/launchctl", "bootstrap", f"gui/{os.getuid()}", str(target)], check=True,timeout=30)
    except BaseException:
        # Bootstrap may have succeeded before a lost response. Keep the descriptor when ownership is confirmed.
        loaded=subprocess.run(["/bin/launchctl","print",f"gui/{os.getuid()}/{LAUNCH_LABEL}"],capture_output=True,timeout=5,check=False)
        if loaded.returncode != 0:
            target.unlink(missing_ok=True)
        raise
    return target
