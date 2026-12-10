"""Authenticated secretary views, explicit user controls and isolated report ingress."""
from __future__ import annotations

import asyncio
import json
from typing import Literal

from fastapi import HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field

from attention.business import deletion
from attention.goals.executions import CAPABILITIES, ProgressReport
from attention.runtime.inbox import Inbox
from attention.followups import FollowUpInput
from attention.task_workspace import WorkspaceChoice,select_workspace,execution_entry
from attention.today import TodayMarks


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ItemChange(Body):
    fields: dict
    expected_revision: int






class ReportingGrant(Body):
    hours: int = Field(default=168, ge=1, le=720)




class LauncherStart(Body):
    launcher_pid: int = Field(gt=0)


class ProcessStarted(Body):
    pid: int = Field(gt=0)


class ProcessFinished(Body):
    exit_code: int


class TodayMark(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=4000)
    state: Literal["done", "progress", "skip", "back", "clear"]
    note: str = Field(default="", max_length=500)


class TaskTool(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: Literal["claude", "codex"]


class InitiativeAction(BaseModel):
    """The user's say on research the secretary started on its own: take it over now, or not at all."""
    model_config = ConfigDict(extra="forbid")
    action: Literal["take_over", "decline"]




class SecretaryName(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=200)


class KitChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["add", "remove"]
    kind: Literal["skill", "plugin", "mcp"]
    id: str = Field(min_length=1, max_length=200)


class Persona(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(max_length=20000)


class ItemRevision(BaseModel):
    """The revision the window last saw, for a change that sends nothing else (delete, restore)."""
    model_config = ConfigDict(extra="forbid")
    expected_revision: int


def mount_secretary_api(app, host, auth):
    from attention.api.terminal import mount_terminal_api
    mount_terminal_api(app, host, auth)
    from attention.agents.interactive import InteractiveSessions
    interactive = InteractiveSessions(host)
    def report_identity(request):
        try:
            return host.executions.authenticate(auth._token(request))
        except PermissionError as error:
            raise HTTPException(401, "Reporting capability is invalid or expired") from error

    @app.get("/v1/community")
    async def community(request: Request):
        auth.require_user(request)
        from attention.community import public_config
        return public_config()

    def items_with_entries(page):
        """Each item says whether the secretary is researching it on its own (the list labels it)."""
        for item in page["items"]:
            item["execution_entry"] = {"initiative": host.initiatives.view(item["id"])}
        return page

    @app.get("/v1/secretary")
    async def secretary_view(request: Request):
        auth.require_user(request)
        with host.store.transaction() as connection:
            row = connection.execute("SELECT * FROM secretary_projections WHERE name='home'").fetchone()
            session = connection.execute(
                "SELECT secretary_id,engine,generation,updated_at FROM secretary_sessions WHERE secretary_id='personal'"
            ).fetchone()
            pending = connection.execute(
                "SELECT COUNT(*) FROM inbox_events WHERE state='pending' AND source IN ('user','timer')"
            ).fetchone()[0]
            decisions = [dict(item) for item in connection.execute(
                "SELECT decision_id,item_id FROM secretary_decisions"
            )]
            named = connection.execute("SELECT value_json FROM settings WHERE key='secretary_name'").fetchone()
        profile = getattr(host.adapter, "profile", None)
        from attention.agents.terminals import SECRETARY
        secretary_terminal = host.terminals.get(SECRETARY) if getattr(host, "terminals", None) else None
        from attention.api.actionable import actionable
        return {
            "actionable": actionable(host),
            "secretary_name": json.loads(named[0]) if named else None,  # unnamed: the window shows the default in its language
            "home": json.loads(row["body_json"]) if row else {"today": [], "conclusions": []},
            "today_marks": TodayMarks(host.store, host.clock).current(),
            "tools": host.tools_available(), "task_tool": host.task_tool(), "stranded": host.stranded_tasks(),
            "secretary_draft_pending": bool(secretary_terminal and secretary_terminal.user_draft_pending),
            "secretary_busy": host.secretary_busy() if hasattr(host, "secretary_busy") else False,
            "home_updated_at": row["updated_at"] if row else None,
            "items": items_with_entries(host.ledger.list_items(limit=200)),
            # The All items list shows open work only; done or cancelled items stay off it on every refresh.
            "open_items": items_with_entries(host.ledger.list_items(limit=200, open_only=True)),
            **host.ledger.structure(),
            "executions": host.executions.list(limit=100),
            "execution_page": host.executions.page(limit=100),
            "knowledge": host.ledger.search_knowledge(limit=30),
            "secretary": dict(session) if session else {"secretary_id": "personal", "engine": "claude"},
            "pending_inputs": pending, "decision_items": decisions,
            "connections": {
                "engine": {"name": "Claude Code", "configured": profile is not None,
                           "model": profile.model if profile else None},
                "search": {"providers": ["bing_public_rss", "duckduckgo_public_html"], "requires_account": False,
                           "verification": "query_time"},
                "slack": {"state": "planned_not_implemented"},
                "executors": CAPABILITIES,
            },
        }

    @app.get("/v1/items")
    async def items(request: Request, query: str = "", limit: int = 100, offset: int = 0, snapshot: str | None = None,
                    open_only: bool = False):
        auth.require_user(request)
        try:
            page = host.ledger.list_items(query, limit, offset, snapshot, open_only)
            for item in page["items"]:
                item["execution_entry"] = execution_entry(host, item["id"])
            return page
        except ValueError as error:
            raise HTTPException(409 if "snapshot changed" in str(error) else 422, str(error)) from error

    @app.get("/v1/items/done")
    async def done_items(request: Request, limit: int = 200, offset: int = 0):
        """The 已完成 page: done items, most recently done first."""
        auth.require_user(request)
        try:
            return host.ledger.list_done(limit, offset)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    def item_results(item_id: str, execution_ids: list[str]) -> list[dict]:
        """Results belong to their task: whatever its executions saved, plus drafts that cite the task as a source."""
        marks = ", ".join("?" for _ in execution_ids) or "NULL"
        with host.store.transaction() as connection:
            rows = connection.execute(
                f"SELECT artifact_id,kind,validation_json,created_at FROM artifacts WHERE goal_id IN ({marks}) "
                "OR source_refs_json LIKE ? ORDER BY created_at DESC LIMIT 50",
                (*execution_ids, '%"' + item_id + '"%')).fetchall()
        return [{"artifact_id": row["artifact_id"], "kind": row["kind"], "created_at": row["created_at"],
                 "satisfied": bool(json.loads(row["validation_json"] or "{}").get("satisfied"))} for row in rows]

    @app.get("/v1/items/{item_id}/followup")
    async def followup_state(item_id:str,request:Request):
        auth.require_user(request)
        try:return {"followup":host.followups.get(item_id)}
        except ValueError:raise HTTPException(404,"Work item not found") from None

    @app.post("/v1/items/{item_id}/followup")
    async def set_followup(item_id:str,body:FollowUpInput,request:Request):
        actor=auth.require_user(request,write=True)
        try:return host.followups.set(item_id,body.due_at,body.purpose,actor)
        except (ValueError,PermissionError):raise HTTPException(409,"Follow-up not changed; check item and time") from None

    @app.post("/v1/items/{item_id}/followup/cancel")
    async def cancel_followup(item_id:str,request:Request):
        actor=auth.require_user(request,write=True)
        try:return host.followups.cancel(item_id,actor)
        except ValueError:raise HTTPException(404,"Work item not found") from None

    @app.post("/v1/items/{item_id}/workspace")
    async def choose_workspace(item_id:str,body:WorkspaceChoice,request:Request):
        actor=auth.require_user(request,write=True)
        try:return select_workspace(host,item_id,body,actor)
        except (ValueError,OSError,PermissionError):raise HTTPException(409,"Workspace not changed; reload item and check folder") from None

    @app.post("/v1/items/{item_id}/discuss")
    async def discuss_item(item_id:str,request:Request):
        actor=auth.require_user(request,write=True)
        from attention.lifecycle import stopped
        if stopped(host):raise HTTPException(409,"Background work is stopped")
        try:item=host.ledger.item(item_id)
        except ValueError:raise HTTPException(404,"Work item not found") from None
        source=Inbox(host.store).receive_user_message("Discuss this task; read its current record before answering: "+item_id+" — "+item["title"],actor,"__office__")
        return {"event_id":source,"item_id":item_id}

    @app.get("/v1/items/{item_id}")
    async def item_detail(item_id: str, request: Request):
        auth.require_user(request)
        try:
            page=host.executions.page(item_id)
            executions=page["executions"]
            return {"item": host.ledger.item(item_id), "history": host.ledger.history(item_id), "followup":host.followups.get(item_id), "execution_entry":execution_entry(host,item_id), "task_session": host.task_session_info(item_id) if hasattr(host,"task_session_info") else None,
                    "progress_requests":[r for e in executions for r in host.progress_requests.list(e['execution_id'])],
                    "executions": executions, "execution_page":page, "results": item_results(item_id, [e["execution_id"] for e in executions])}
        except ValueError as error:
            raise HTTPException(404, "Work item not found") from error

    @app.post("/v1/items/{item_id}")
    async def change_item(item_id: str, body: ItemChange, request: Request):
        actor = auth.require_user(request, write=True)
        try:
            with host.store.transaction():
                source = Inbox(host.store).receive_user_message(
                    "Explicit item update: " + json.dumps({"item_id": item_id, **body.model_dump()}, ensure_ascii=False),
                    actor, item_id,
                )
                item = host.ledger.update_item(item_id, body.fields, body.expected_revision, actor, [source])
            if item["stage"] == "completed" or item.get("capture_only"):
                await host.stop_item_executions(item_id, actor)
            return item
        except (ValueError, PermissionError) as error:
            raise HTTPException(409, str(error)) from error

    @app.post("/v1/items/{item_id}/session")
    async def task_session(item_id: str, request: Request):
        """"去推进": open this task's one session, creating it on first use."""
        actor = auth.require_user(request, write=True)
        from attention.goals.secretary import ToolUnavailable
        try:
            return await host.open_task_session(actor, item_id)
        except ToolUnavailable as gone:
            # Not an error to show and forget: the window offers to continue in the other tool.
            return {"tool_unavailable": {"tool": gone.tool, "other": gone.other, "other_available": gone.other_available,
                                         "message": str(gone)}}
        except (ValueError, PermissionError) as error:
            raise HTTPException(409, str(error)) from error

    @app.post("/v1/executions/{execution_id}/terminal")
    async def reopen_terminal(execution_id: str, request: Request):
        actor = auth.require_user(request, write=True)
        try:
            return await host.reopen_execution_terminal(actor, execution_id)
        except (ValueError, PermissionError) as error:
            raise HTTPException(409, str(error)) from error

    @app.get("/v1/tools")
    async def tools(request: Request):
        """For the first-run choice: what's on this computer, what the user used last, and whether they have chosen."""
        auth.require_user(request)
        return {"available": host.tools_available(), "recent": host.recent_tool(), "chosen": host.tool_chosen(),
                "current": host.task_tool()}

    @app.post("/v1/tools/recheck")
    async def recheck_tools(request: Request):
        auth.require_user(request, write=True)
        return {"available": await asyncio.to_thread(host.recheck_tools)}

    @app.post("/v1/settings/task-tool")
    async def choose_task_tool(body: TaskTool, request: Request):
        """Which CLI new task sessions use. Existing tasks keep the one they were started with."""
        actor = auth.require_user(request, write=True)
        try:
            chosen = await asyncio.to_thread(host.set_task_tool, actor, body.tool)   # may start Codex once (hook trust)
        except (ValueError, PermissionError) as error:
            raise HTTPException(409, str(error)) from error
        if hasattr(host, "recheck_setup"):
            await host.recheck_setup()   # the secretary's startup checks follow its tool
        return {"task_tool": chosen, "setup": host.setup}

    @app.post("/v1/tools/move-stranded")
    async def move_stranded(body: TaskTool, request: Request):
        """Settings' "一起改用": tasks whose tool can't be used now continue in the chosen one."""
        actor = auth.require_user(request, write=True)
        try:
            return await host.move_stranded(actor, body.tool)
        except (ValueError, PermissionError) as error:
            raise HTTPException(409, str(error)) from error

    @app.post("/v1/items/{item_id}/initiative")
    async def item_initiative(item_id: str, body: InitiativeAction, request: Request):
        """我来接手 (queued research starts now, as the user's) or 停下 / 不用调研 (nothing more on its own)."""
        auth.require_user(request, write=True)
        try:
            if body.action == "take_over":
                return {"terminal": await host.initiatives.take_over(item_id)}
            host.initiatives.decline(item_id)
            return {"declined": True}
        except (ValueError, PermissionError) as error:
            raise HTTPException(409, str(error)) from error

    @app.post("/v1/items/{item_id}/tool")
    async def move_task_to_tool(item_id: str, body: TaskTool, request: Request):
        """"改用 Codex / Claude Code 继续" from the task's details."""
        actor = auth.require_user(request, write=True)
        try:
            return await host.switch_task_tool(actor, item_id, body.tool)
        except (ValueError, PermissionError) as error:
            raise HTTPException(409, str(error)) from error

    @app.post("/v1/home/today")
    async def mark_today(body: TodayMark, request: Request):
        """The user's own mark on a today entry: done completes the item, progress and not-today tell the secretary."""
        actor = auth.require_user(request, write=True)
        from uuid import uuid4
        from attention.contracts import RuntimeEvent
        marks = TodayMarks(host.store, host.clock)
        try:
            item = host.ledger.item(body.item_id)
        except ValueError:
            raise HTTPException(404, "Work item not found") from None

        def tell_secretary(verdict, note=""):
            host.store.ingest(RuntimeEvent(
                event_id=str(uuid4()), source="user", source_key="today-mark:" + str(uuid4()), kind="user.feedback",
                goal_id="__office__", payload={"verdict": verdict, "item_id": body.item_id, "text": body.text, "note": note},
                created_at=host.clock.now()), actor)

        def from_today(stage):
            return Inbox(host.store).receive_user_message(
                "Explicit item update from today's list: " + json.dumps({"item_id": body.item_id, "stage": stage}, ensure_ascii=False),
                actor, body.item_id)

        def set_stage(stage):
            with host.store.transaction():
                return host.ledger.update_item(body.item_id, {"stage": stage}, host.ledger.item(body.item_id)["revision"], actor,
                                               [from_today(stage)])

        try:
            # Today's ✓ follows the item: leaving 做完了 for any other state (还没做, 做了一部分, 今天不做) reopens it,
            # the same as 恢复 on the 已完成 page, wherever it was done.
            if body.state != "done" and item["stage"] == "completed":
                with host.store.transaction():
                    host.ledger.restore_item(body.item_id, item["revision"], actor, [from_today("reopened")])
            if body.state == "clear":
                # 还没做: back on today's list at once, as unmarked, whether or not the secretary's list still has it.
                marks.mark(body.item_id, "back", text=body.text)
                tell_secretary("undo")
                return {"marks": marks.current()}
            if body.state == "done":
                if item["stage"] != "completed":
                    set_stage("completed")
                    await host.stop_item_executions(body.item_id, actor)
                marks.mark(body.item_id, "done", text=body.text)
            elif body.state == "back":
                # 放回今天: on today's list again at once, whether or not the secretary's list still has it.
                marks.mark(body.item_id, "back", text=body.text)
                tell_secretary("put_back")
            else:
                marks.mark(body.item_id, body.state, body.note, text=body.text)
                tell_secretary("progress" if body.state == "progress" else "not_today", body.note)
            return {"marks": marks.current()}
        except (ValueError, PermissionError) as error:
            raise HTTPException(409, str(error)) from error

    @app.post("/v1/secretary/name")
    async def rename_secretary(body: SecretaryName, request: Request):
        auth.require_user(request, write=True)
        name = body.name.strip()
        if not 1 <= len(name) <= 20 or any(ch in name for ch in "\r\n\t"):
            raise HTTPException(422, "Name must be 1-20 characters on one line")
        with host.store.transaction() as connection:
            connection.execute("INSERT INTO settings(key,value_json) VALUES ('secretary_name',?) "
                               "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json", (json.dumps(name),))
        return {"secretary_name": name}

    def secretary_kit_store():
        found = getattr(host, "kit", None)
        if found is None:
            from attention.i18n import tr
            raise HTTPException(409, tr("Skill 和 MCP 设置在当前安装方式下不可用"))
        return found

    @app.get("/v1/secretary/kit")
    async def secretary_kit(request: Request):
        """The secretary's Skills, MCP servers and persona, plus what the user's own Claude or Codex (the secretary's
        tool) has that could be added."""
        auth.require_user(request)
        return await asyncio.to_thread(lambda: secretary_kit_store().listing(host.task_tool()))

    @app.post("/v1/secretary/kit")
    async def change_kit(body: KitChange, request: Request):
        auth.require_user(request, write=True)
        try:
            tool = await asyncio.to_thread(host.task_tool)
            if body.action == "add":
                await asyncio.to_thread(secretary_kit_store().add, body.kind, body.id, tool)
            else:
                await asyncio.to_thread(secretary_kit_store().remove, body.kind, body.id, tool)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        host._restart_secretary_later()  # Skills and MCP load when the secretary starts
        return await asyncio.to_thread(secretary_kit_store().listing, tool)

    @app.post("/v1/secretary/persona")
    async def change_persona(body: Persona, request: Request):
        auth.require_user(request, write=True)
        try:
            kit = secretary_kit_store()
            previous = kit.persona()
            kit.set_persona(body.text)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        if previous != body.text:
            host._restart_secretary_later()
        return {"persona": kit.persona()}

    @app.post("/v1/items/{item_id}/delete")
    async def delete_item(item_id: str, body: ItemRevision, request: Request):
        actor = auth.require_user(request, write=True)
        try:
            result = deletion.delete_item(host, item_id, body.expected_revision, actor)
            await host.stop_item_executions(item_id, actor)
            return result
        except (ValueError, PermissionError) as error:
            raise HTTPException(409, str(error)) from error

    @app.post("/v1/items/{item_id}/restore")
    async def restore_item(item_id: str, body: ItemRevision, request: Request):
        """Put a done item back on the list (the 已完成 page's 恢复)."""
        actor = auth.require_user(request, write=True)
        try:
            with host.store.transaction():
                source = Inbox(host.store).receive_user_message(
                    "Explicit item restore: " + json.dumps({"item_id": item_id}), actor, item_id)
                restored = host.ledger.restore_item(item_id, body.expected_revision, actor, [source])
            # Back on the list: whatever it was marked on Today's list, it is there again today, unmarked (还没做).
            marks = TodayMarks(host.store, host.clock)
            mark = marks.current().get(item_id)
            if mark and mark.get("state") != "back":
                marks.mark(item_id, "back", text=mark.get("text", ""))
            return restored
        except (ValueError, PermissionError) as error:
            raise HTTPException(409, str(error)) from error

    @app.get("/v1/ledger/export")
    async def export(request: Request):
        auth.require_user(request)
        return PlainTextResponse(host.ledger.export_markdown(), headers={
            "Content-Disposition": 'attachment; filename="secretary-ledger.md"',
            "Content-Security-Policy": "default-src 'none'",
        })

    @app.get("/v1/executions")
    async def execution_page(request: Request, item_id: str | None = None, limit: int = 100, offset: int = 0, snapshot: str | None = None):
        auth.require_user(request)
        try:
            return host.executions.page(item_id,limit,offset,snapshot)
        except ValueError as error:
            raise HTTPException(409 if "snapshot changed" in str(error) else 422,str(error)) from error

    @app.get("/v1/executions/{execution_id}")
    async def execution_detail(execution_id: str, request: Request):
        auth.require_user(request)
        try:
            return {"execution": host.executions.get(execution_id), "reports": host.executions.reports(execution_id)}
        except ValueError as error:
            raise HTTPException(404, "Execution not found") from error

    @app.post("/v1/executions/{execution_id}/reporting-access")
    async def grant_reporting(execution_id: str, body: ReportingGrant, request: Request):
        actor = auth.require_user(request, write=True)
        try:
            return host.executions.issue_token(execution_id, actor, body.hours)
        except (ValueError, PermissionError) as error:
            raise HTTPException(409, str(error)) from error

    @app.post("/v1/executions/{execution_id}/connection-kit")
    async def kit(execution_id: str, request: Request):
        actor = auth.require_user(request, write=True)
        try:
            from attention.agents.connections import connection_kit
            result = connection_kit(host, execution_id, actor)
            return {key: value for key, value in result.items() if key != "config_path"}
        except (ValueError, PermissionError, OSError) as error:
            raise HTTPException(409, "Unable to prepare this scoped connection") from error

    @app.post("/v1/executions/{execution_id}/open")
    async def open_execution(execution_id: str, request: Request):
        actor = auth.require_user(request, write=True)
        try:
            return interactive.prepare(execution_id, actor)
        except (ValueError, PermissionError) as error:
            raise HTTPException(409, str(error)) from error

    @app.post("/v1/interactive/start")
    async def interactive_start(body: LauncherStart, request: Request):
        try:
            return interactive.start(auth._token(request), body.launcher_pid)
        except (ValueError, PermissionError, OSError) as error:
            raise HTTPException(409, "Interactive session is unavailable or ticket expired") from error

    @app.post("/v1/interactive/started")
    async def interactive_started(body: ProcessStarted, request: Request):
        try:
            return interactive.started(auth._token(request), body.pid)
        except (ValueError, PermissionError, OSError) as error:
            raise HTTPException(409, "Interactive process ownership was not verified") from error

    @app.post("/v1/interactive/finish")
    async def interactive_finish(body: ProcessFinished, request: Request):
        try:
            return await interactive.finish(auth._token(request), body.exit_code)
        except (ValueError, PermissionError, OSError) as error:
            raise HTTPException(409, "Interactive session acknowledgement failed") from error

    @app.post("/v1/executions/{execution_id}/continue")
    async def continue_stopped_execution(execution_id: str, request: Request):
        actor = auth.require_user(request, write=True)
        try:
            return await host.resume_execution(execution_id, actor)
        except (ValueError, PermissionError) as error:
            raise HTTPException(409, str(error)) from error

    @app.post("/v1/executions/{execution_id}/stop")
    async def stop_execution(execution_id: str, request: Request):
        actor = auth.require_user(request, write=True)
        try:
            execution = host.executions.get(execution_id)
            host.executions.revoke(execution_id, actor)
            host.terminals.stop(execution_id)
            if execution["goal_id"]:
                await host.supervisor.pause_goal(execution["goal_id"])
            return {"stopped": True}
        except (ValueError, PermissionError) as error:
            raise HTTPException(409, str(error)) from error

    @app.get("/v1/reporting/handoff")
    async def reporting_handoff(request: Request):
        ident = report_identity(request)
        execution = host.executions.get(ident)
        return {
            "execution_id": ident, "handoff": execution["handoff"],
            "last_sequence": execution["last_sequence"], "state": execution["state"],
        }

    @app.post("/v1/reporting/progress")
    async def progress(body: ProgressReport, request: Request):
        ident = report_identity(request)
        try:
            return host.executions.receive(ident, body.model_dump(mode="json"))
        except (ValueError, PermissionError) as error:
            raise HTTPException(409, str(error)) from error
