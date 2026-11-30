"""Authenticated local work-window APIs; model execution is driven by Host, not view refresh."""
import asyncio
import json
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field

from attention.api.auth import LocalAuth
from attention.api.views import ViewService
from attention.contracts import RuntimeSettings
from attention.delivery import DeliveryService


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")



class DecisionAnswer(Body):
    answer: dict[str, Any]
    payload_hash: str


class InterfaceLanguage(Body):
    language: str


class Control(Body):
    action: str


class ToolCall(Body):
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


def create_app(host, paths, settings) -> FastAPI:
    app = FastAPI(title="Attention", docs_url=None, redoc_url=None, openapi_url=None)
    @app.middleware("http")
    async def local_response_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    auth = LocalAuth(host)
    app.state.auth, app.state.host = auth, host
    views, delivery = ViewService(host.store), DeliveryService(host.store)
    resources = Path(__file__).resolve().parents[1] / "resources" / "web"

    @app.get("/")
    async def window():
        # The page starts in the user's language, so English users never see a flash of Chinese.
        from attention import i18n
        page = (resources / "secretary.html").read_text(encoding="utf-8").replace(
            '<html lang="zh-CN">', '<html lang="' + ("en" if i18n.current() == "en" else "zh-CN") + '">', 1)
        return HTMLResponse(page, headers={"Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
                                                             "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"})

    @app.get("/logo.png")
    async def logo():
        return FileResponse(resources / "logo.png", media_type="image/png")

    @app.get("/favicon.svg")
    async def icon():
        return FileResponse(resources / "favicon.svg", media_type="image/svg+xml")

    @app.get("/app.css")
    async def stylesheet():
        return FileResponse(resources / "app.css", media_type="text/css")

    @app.get("/strings.js")
    async def strings():
        return FileResponse(resources / "strings.js", media_type="text/javascript")

    @app.get("/secretary.js")
    async def secretary_javascript():
        return FileResponse(resources / "secretary.js", media_type="text/javascript")

    @app.get("/secretary.css")
    async def secretary_stylesheet():
        return FileResponse(resources / "secretary.css", media_type="text/css")

    XTERM = {"xterm.js": "text/javascript", "addon-fit.js": "text/javascript", "xterm.css": "text/css"}

    @app.get("/xterm/{name}")
    async def xterm_asset(name: str):
        if name not in XTERM:
            raise HTTPException(404, "Not found")
        return FileResponse(resources / "xterm" / name, media_type=XTERM[name])

    @app.get("/v1/identity")
    async def identity(request: Request):
        import os
        auth.require_user(request)
        return {"boot_id": getattr(app.state, "boot_id", None), "pid": os.getpid()}

    @app.post("/v1/settings/language")
    async def set_language(body: InterfaceLanguage, request: Request):
        """The user picked the interface language in Settings."""
        auth.require_user(request, write=True)
        from attention import i18n
        previous = i18n.current()
        try:
            language = i18n.save(host.store, body.language)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        if language != previous and hasattr(host, "_restart_secretary_later"):
            host._restart_secretary_later()  # the secretary is told the interface language when it starts
        if getattr(host, "setup", None) is not None and not host.setup.get("ok"):
            host.setup = None  # re-check so the explanation is shown in the new language
        return {"language": language}

    @app.post("/v1/updates")
    async def update_settings(request: Request):
        """Turn the once-a-day new-version check on or off."""
        auth.require_user(request, write=True)
        body = await request.json()
        if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
            raise HTTPException(422, "enabled must be true or false")
        host.updates.set_enabled(body["enabled"])
        return host.updates.state()

    @app.post("/v1/updates/check")
    async def check_update_now(request: Request):
        """The user clicked "检查更新": ask GitHub for the latest version now."""
        auth.require_user(request, write=True)
        from attention import release
        if not release.REPOSITORY:
            return host.updates.state()
        await asyncio.to_thread(host.updates.run)
        return host.updates.state()

    @app.post("/v1/setup/check")
    async def setup_check(request: Request):
        """The welcome screen or "重新检查": run the checks again; {"model": false} runs only the free ones."""
        auth.require_user(request, write=True)
        try:
            body = await request.json()
        except ValueError:
            body = {}
        return await host.recheck_setup(call_model=not (isinstance(body, dict) and body.get("model") is False))

    @app.post("/v1/onboarding/done")
    async def onboarding_done(request: Request):
        """The welcome screen finished: from now on the window opens straight to the home page."""
        auth.require_user(request, write=True)
        with host.store.transaction() as connection:
            connection.execute("INSERT INTO settings(key,value_json) VALUES ('onboarded','true') "
                               "ON CONFLICT(key) DO UPDATE SET value_json='true'")
        return {"onboarded": True}

    @app.get("/v1/status")
    async def status(request: Request):
        auth.require_user(request)
        try:
            result = views.snapshot()
            result["notifications"] = delivery.pending()
            configured = getattr(host.adapter,"profile",None) is not None
            from attention.lifecycle import stopped,stop_state
            work_stopped=stopped(host)
            result["service"].update(work_stopped=work_stopped,stop_confirmed=stop_state(host).get("confirmed",False))
            enabled = bool(getattr(app.state,"model_execution_enabled",False)) and not work_stopped
            verified = False
            if configured and enabled:
                boot_started = getattr(app.state,"model_configured_at",
                                       getattr(app.state,"boot_started_at",host.clock.now().isoformat()))
                with host.store.transaction() as connection:
                    verified = connection.execute("SELECT 1 FROM inbox_events e JOIN runs r ON e.run_id=r.run_id WHERE e.kind='agent.initialized' AND r.started_at>=? AND r.state IN ('succeeded','waiting_user','waiting_workers') LIMIT 1",(boot_started,)).fetchone() is not None
            result["service"].update({"model_state":"unconfigured" if not configured else "disabled" if not enabled else "ready" if verified else "unverified",
                                     "model_execution_enabled":enabled,"live_engine_verified":verified,
                                     "availability":availability(), "activity":activity()})
            # For the desktop pet: things waiting on the user (pending decisions, results to accept) and how many
            # items the user has accepted so far (it celebrates when this grows).
            # Whether the user's Claude can run the secretary; when not, the reason and the fix (shown in the window).
            result["service"]["setup"] = getattr(host, "setup", None)
            from attention import __version__
            result["service"]["version"] = __version__
            from attention import i18n
            result["service"]["language"] = i18n.current()
            with host.store.transaction() as connection:
                result["service"]["onboarded"] = connection.execute("SELECT 1 FROM settings WHERE key='onboarded'").fetchone() is not None
            result["service"]["update"] = host.updates.state() if getattr(host, "updates", None) else None
            result["service"]["awaiting_trust"] = any(t["awaiting_trust"] for t in host.terminals.listing()) if hasattr(host, "terminals") else False
            result["service"]["awaiting_login"] = next((t["tool"] for t in host.terminals.listing()
                                                        if t["key"] == "secretary" and t.get("awaiting_login")), None) if hasattr(host, "terminals") else None
            stages = host.ledger.stage_counts()
            from attention.api.actionable import actionable
            actions = actionable(host)
            result["actionable"] = actions
            result["service"].update(waiting_on_you=actions["waiting_count"],
                                     pending_decision_count=actions["decision_count"],
                                     results_to_review_count=actions["result_count"],
                                     completed_count=stages.get("completed", 0))
            if configured and enabled:
                with host.store.transaction() as connection:
                    loop_error = connection.execute("SELECT 1 FROM settings WHERE key='host_loop_error'").fetchone()
                    last = connection.execute(
                        "SELECT state FROM runs WHERE role='main' AND started_at>=? ORDER BY rowid DESC LIMIT 1",
                        (boot_started,),
                    ).fetchone()
                if loop_error or (last and last["state"] in {"failed", "timed_out"}):
                    result["service"].update(model_state="error", reason="host_loop_error" if loop_error else "last_run_failed")
            return result
        except (OSError, ValueError) as error:
            raise HTTPException(503, "Business/runtime state unavailable") from error

    @app.get("/v1/artifacts/{artifact_id}")
    async def artifact(artifact_id: str, request: Request):
        auth.require_user(request)
        with host.store.transaction() as connection:
            row = connection.execute("SELECT goal_id FROM artifacts WHERE artifact_id=?", (artifact_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Artifact not found")
        try:
            item = host.artifacts.get(artifact_id, SimpleNamespace(goal_id=row[0]))
        except (OSError, ValueError) as error:
            raise HTTPException(409, "Artifact integrity check failed") from error
        return PlainTextResponse(item.path.read_text(encoding="utf-8"), headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'"})

    def availability():
        configured = getattr(host.adapter, "profile", None) is not None
        from attention.lifecycle import stopped
        enabled = bool(getattr(app.state, "model_execution_enabled", False)) and not stopped(host)
        checker = getattr(host, "availability", None)
        if checker is None:
            return None
        return checker.state(configured, enabled)

    def activity():
        """Working only while an agent is actually mid-turn; a resident idle terminal is resting."""
        terminals = getattr(host, "terminals", None)
        if terminals is not None and terminals.available():
            return "working" if any(t["open"] and not t["idle"] for t in terminals.listing()) else "resting"
        with host.store.transaction() as connection:
            busy = connection.execute("SELECT 1 FROM runs WHERE state IN ('queued','running') LIMIT 1").fetchone()
        return "working" if busy else "resting"

    @app.post("/v1/decisions/{decision_id}/resolve")
    async def decide(decision_id: str, body: DecisionAnswer, request: Request):
        actor = auth.require_user(request, write=True)
        try:
            event = host.decisions.resolve(decision_id, body.answer, actor, body.payload_hash)
        except ValueError as error:
            raise HTTPException(409, "Decision changed or was already resolved differently") from error
        return {"event_id": event.event_id, "status": "queued"}

    @app.post("/v1/settings")
    async def configure(body: RuntimeSettings, request: Request):
        auth.require_user(request, write=True)
        try:
            if body.timezone:
                ZoneInfo(body.timezone)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise HTTPException(422, "Unknown timezone") from error
        with host.store.transaction() as connection:
            connection.execute("INSERT INTO settings(key,value_json) VALUES ('runtime_settings',?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                               (body.model_dump_json(),))
        host.supervisor.quota.settings = body
        if hasattr(host.adapter, "settings"):
            host.adapter.settings = body
        return {"status": "saved"}

    @app.post("/v1/control")
    async def control(body: Control, request: Request):
        actor=auth.require_user(request, write=True)
        from attention.lifecycle import stop_work,clear_stop
        if body.action in {"stop_work","stop"}:
            try:result=await stop_work(host)
            except PermissionError:raise HTTPException(409,"Background stop not confirmed; stay open and retry") from None
            if body.action=="stop":
                if not hasattr(app.state,"shutdown"):raise HTTPException(409,"Shutdown is unavailable")
                app.state.shutdown.set()
            return result
        if body.action=="start_work":
            from attention.lifecycle import stopped
            if stopped(host) and (any(t.alive() for t in host.terminals.terminals.values()) or host.supervisor.process_registry.active_run_ids()):
                raise HTTPException(409,"Previous processes are not confirmed stopped")
            clear_stop(host,actor)
            host.supervisor.user_stopping=False
            return {"status":"started"}
        raise HTTPException(400, "Unsupported control action")

    @app.post("/v1/tools/call")
    async def tool(body: ToolCall, request: Request):
        context = auth.require_run(request)
        try:
            return await host.dispatcher.call(context, body.name, body.arguments)
        except (ValueError, PermissionError, KeyError) as error:
            # Tell the agent why (e.g. a revision changed), so it can reload and retry instead of guessing.
            detail = str(error).strip() or type(error).__name__
            return {"status": "error", "reason": f"{type(error).__name__}: {detail}"[:500]}

    @app.post("/v1/tools/check")
    async def tool_check(body: ToolCall, request: Request):
        context = auth.require_run(request)
        action = {"WebSearch": "web_search", "WebFetch": "web_fetch"}.get(body.name, body.name)
        return host.policy.check(context, action, body.arguments).model_dump(mode="json")

    @app.post("/v1/delivery/{message_id}/ack")
    async def acknowledge(message_id: str, request: Request):
        delivery.ack(message_id, auth.require_user(request, write=True))
        return {"status": "acknowledged"}

    from attention.api.secretary import mount_secretary_api
    mount_secretary_api(app, host, auth)
    return app
