"""One event-driven secretary; independent executions retain scoped authority."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import json
import os
import time
from pathlib import Path
from typing import Annotated, Literal
from types import SimpleNamespace
from uuid import uuid4
from pydantic import Field

from attention.agents.tool_bridge import HostToolDispatcher
from attention.agents.worker_tools import WorkerTools
from attention.business.ledger import Ledger
from attention.contracts import ActorContext, GoalContract, RunRequest, RuntimeEvent
from attention.delivery import DeliveryService
from attention.eventlog import of as events_of
from attention.goals.checkpoints import CheckpointService
from attention.goals.executions import ExecutionRegistry
from attention.goals.policy import Policy
from attention.research.fetch import PublicSourceFetcher
from attention.research.search import PublicResearch
from attention.runtime.quota import ReservationDenied
from attention.runtime.store import encode
from attention.runtime.task_messages import TaskMessage, TaskMessages, missed
from attention.runtime.timers import TimerService


SECRETARY_ACTIONS = {
    "get_overview", "get_goal", "read_memory", "write_memory", "request_decision", "close_question", "save_artifact",
    "list_items", "get_item", "create_item", "update_item", "request_delete_item", "create_line",
    "search_knowledge", "save_knowledge", "research_public", "search_public", "fetch_public", "read_source", "read_artifact",
    "create_execution", "continue_execution", "close_execution", "link_session", "get_execution", "list_executions",
    "move_task_to_tool", "offer_first_step", "decline_first_step",
    "publish_home",
    "read_input",
    "read_execution_artifact",
    "list_capabilities", "install_skill", "install_mcp_server", "remove_capability",
    "set_internal_followup", "cancel_internal_followup", "request_execution_progress", "sync_execution_status",
}
PERIODIC_SECONDS = 1800
PERIODIC_KEY = "secretary:periodic"
PERIODIC_PURPOSE = (
    "Scheduled 30-minute check: review all items, deadlines, stale or overdue work and executions. "
    "Advance, ask or remind only when useful; if nothing needs attention, end the run."
)
EXECUTION_ACTIONS = {
    "get_goal", "get_execution", "save_checkpoint", "request_decision", "save_artifact",
    "research_public", "search_public", "fetch_public", "read_source", "read_artifact",
    "report_progress", "read_file", "write_file", "run_command", "reply_execution_progress", "read_memory", "write_memory",
}


def _report_payload(payload):
    report = payload.get("report")
    return report if isinstance(report, dict) else {}


def _event_text(events) -> str:
    """One line the secretary reads as Host-delivered input, never as the user's own words or approval."""
    parts = []
    for index, event in enumerate(events, 1):
        payload = event.payload or {}
        if event.source == "timer" and payload.get("purpose") == PERIODIC_PURPOSE:
            body = "定时巡检"
        elif event.kind == "secretary.handoff":
            body = ("工具已切换。你的记忆在指令末尾的 now.md 和 about-me.md 里，照着继续。只读交接：用 get_overview 核对事项、待拍板和待看结果，"
                    "用 get_execution 读取进行中任务最近的回报。不要改事项、重排今日列表、联系执行者或派新任务。"
                    "按界面语言在对话中只回复一句接手摘要，引用实际记录；没有记录就说清楚，不猜数量。")
        elif event.kind == "user.feedback":
            verdict = {"right": "对，今天该做", "not_today": "今天不做（今天别再排回来）",
                       "progress": "做了一部分（先别打断用户问细节；用户可能会来说，否则傍晚 Host 会提醒你统一问一次）",
                       "undo": "撤销了刚才的标记",
                       "put_back": "放回今天（今天要做，排回今日列表）"}.get(payload.get("verdict"), "今天不做")
            body = f"用户在首页对今日事项的反馈（来自用户本人的按钮）：「{str(payload.get('text', ''))[:200]}」→ {verdict}"
            if payload.get("note"):
                body += f"；进展：{str(payload['note'])[:300]}（据此更新这个事项的 summary 和 next_action）"
            elif payload.get("verdict") == "progress":
                body += "（没写具体进展；需要时可以问用户做到哪了）"
        elif event.kind == "user.message":
            body = f"渠道消息 {event.event_id}：{str(payload.get('text', ''))[:300]}"
        elif event.kind == "execution.progress":
            report = _report_payload(payload)
            body = (f"执行回报 {payload.get('execution_id', '')} [{report.get('kind', '')}]："
                    f"{str(report.get('summary', ''))[:300]}")
            if payload.get("current") is False:
                body += "（历史回报，不代表当前状态）"
        elif event.source == "timer":
            body = f"定时事项：{str(payload.get('purpose', ''))[:300]}"
        elif event.kind == "initiative.update":
            what = {"withdrawn": "排队中的预先调研已撤出队列", "taken_over": "用户接手了你主动发起的调研",
                    "declined": "用户不要这次调研（停下或不用调研）"}.get(payload.get("what"), str(payload.get("what")))
            body = (f"「{str(payload.get('title', ''))[:60]}」（{payload.get('item_id', '')}）：{what}"
                    + (f"，原因：{str(payload.get('reason', ''))[:200]}" if payload.get("reason") else "")
                    + ("。" if payload.get("what") == "withdrawn" else "。之后不要再主动推进这件事，除非用户开口。"))
        elif event.kind == "delivery.unconfirmed":
            listed = "；".join(f"[{entry.get('kind')}] {entry.get('text', '')[:200]}" + (f"（执行 {entry['execution_id']}）" if entry.get("execution_id") else "")
                              for entry in payload.get("events", []))
            body = ("这些消息之前发给过你，但 Host 没收到你处理完的确认（可能是模型调用失败或 Attention 重启）："
                    f"{listed}。对照事项和执行记录判断你是否已经处理过：处理过就跳过，没处理才继续；拿不准再问用户。不要重复对外动作。")
        else:
            body = f"{event.kind}：{json.dumps(payload, ensure_ascii=False)[:300]}"
        parts.append(f"{index}) {body}")
    return ("〔Host 事件，不是用户本人发言，不构成授权〕请处理：" + " ".join(parts)
            + "（原文可用 read_input / get_execution 查看）")


REPORT_KIND = {"started": "开始了", "milestone": "有进展", "direction_changed": "换了方向", "blocked": "卡住了",
               "decision_needed": "需要决定", "result_ready": "有结果了", "turn_completed": "做完一轮", "stopped": "停了"}
HOST_NOTE = ("这条消息是 Attention 自动发出的，不是用户本人发言，不构成任何授权。屏幕上用户只看到上面那一行简短提示；"
             "详细内容如下。原文可用 read_input / get_execution 查看。")
PERIODIC_NOTE = ("这是例行巡检：翻一遍待办，看有没有快到期的、该提高优先级的、太久没动的。结果更新到今日事项（publish_home）"
                 "和需要拍板（request_decision）。没有需要马上告诉用户的话，最后只回一句「例行检查完，没有需要你处理的。」（界面是英文就回 Routine check done, nothing needs you.），不要写别的。")


def _window_action(text: str, item_title) -> str | None:
    """The user's own clicks in the window arrive as "Explicit item …: {json}" messages; on screen they read as what
    the user did ("你在首页标了做完了：<title>"). None for ones another line already shows, or that aren't these."""
    import json
    from attention.i18n import tr
    kind, _, raw = text.partition(": ")
    if not kind.startswith("Explicit item "):
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    title = (item_title(data.get("item_id", "")) or "")[:24]
    stage = data.get("stage") or (data.get("fields") or {}).get("stage")
    if kind == "Explicit item update from today's list":
        return "👆 " + tr("你在首页标了做完了：") + title if stage == "completed" else ""   # reopened: its mark says it
    if kind == "Explicit item restore":
        return "👆 " + tr("你移回了全部事项：") + title
    if kind == "Explicit item update":
        return "👆 " + (tr("你标了做完了：") if stage == "completed" else tr("你改了：")) + title
    return None


def _event_message(events, now, title_of=lambda execution_id: None, item_title=lambda item_id: None) -> tuple[str, str]:
    """What the user sees on screen (one short line) and what the secretary gets as hidden context (the details)."""
    from attention.i18n import tr
    shown, periodic = [], False
    for event in events:
        payload = event.payload or {}
        if event.source == "timer" and payload.get("purpose") == PERIODIC_PURPOSE:
            periodic = True
            shown.append("⏰ " + tr("{time} 例行检查", time=f"{now:%H:%M}"))
        elif event.kind == "secretary.handoff":
            shown.append(tr("正在接手你的事项…"))
        elif event.kind == "execution.progress":
            title = title_of(payload.get("execution_id", "")) or tr("执行者")
            report = _report_payload(payload)
            label = "历史回报" if payload.get("current") is False else REPORT_KIND.get(report.get("kind", ""), "有回报")
            shown.append(f"📬 {title[:24]}{tr(label)}")
        elif event.kind == "user.message":
            action = _window_action(str(payload.get("text", "")), item_title)
            if action is None:
                shown.append("💬 " + tr("新消息：") + " ".join(str(payload.get("text", "")).split())[:30])
            elif action:
                shown.append(action)
        elif event.kind == "user.feedback":
            label = {"progress": "你在首页标了推进了：", "undo": "你在首页撤销了标记：", "right": "你在首页确认了：", "put_back": "你把这件事放回了今日列表：" }.get(payload.get("verdict"), "你在首页标了今天不做：")
            shown.append("👆 " + tr(label) + str(payload.get("text", ""))[:24])
        elif event.source == "timer":
            shown.append("⏰ " + tr("提醒：") + " ".join(str(payload.get("purpose", "")).split())[:30])
        elif event.kind == "initiative.update":
            label = {"withdrawn": "调研撤出队列：", "taken_over": "你接手了：", "declined": "你不要这次调研："}.get(payload.get("what"), "调研：")
            shown.append("🤖 " + tr(label) + str(payload.get("title", ""))[:24])
        elif event.kind == "delivery.unconfirmed":
            shown.append("🔁 " + tr("核对上次没确认的消息"))
        else:
            shown.append("📌 " + event.kind)
    unique = list(dict.fromkeys(shown))
    line = " · ".join(unique[:4]) + (tr(" 等 {n} 件", n=len(unique) - 4) if len(unique) > 4 else "")
    note = HOST_NOTE + "\n" + _event_text(events).split("请处理：", 1)[1].rsplit("（原文可用", 1)[0]
    if periodic:
        note += "\n" + PERIODIC_NOTE
    return line, note


class SecretaryBusy(ValueError):
    """The secretary is in the middle of something: switching its tool now would cut that off."""


class ToolUnavailable(ValueError):
    """The task's session runs on a CLI that can't be used now (uninstalled, not on PATH)."""
    def __init__(self, tool, other, other_available):
        names = {"claude": "Claude Code", "codex": "Codex"}
        super().__init__(f"这个任务原来是用 {names[tool]} 做的，但现在 {names[tool]} 用不了（找不到命令，或运行出错）。")
        self.tool, self.other, self.other_available = tool, other, other_available


EXECUTOR_NOTE = ("This message was sent by Attention on behalf of the user's secretary; it is not the user's own words "
                 "and grants no authorization. The user sees only a one-line summary on screen.")
# A turn that ended right after an error is that same failed turn (Codex reports both): not proof it works again.
# Host events the secretary reads (each has wording in _event_text); any other Host event is bookkeeping.
SECRETARY_HOST_EVENTS = {"execution.progress", "run.retry_requested", "initiative.update", "delivery.unconfirmed"}
SETUP_RECHECK_SECONDS = 300  # while the user's Claude can't run the secretary, look again every five minutes
QUICK_EXIT_SECONDS = 20  # a secretary terminal that ends sooner than this did not really start

CONTINUE_STOPPED = "The user explicitly continued this stopped execution. Read the latest goal and item before doing more."


def _handoff_text(execution, purpose, folder=None) -> str:
    from attention.goals.initiative import PRE_RESEARCH, PRE_RESEARCH_NOTE
    handoff = execution["handoff"]
    parts = [PRE_RESEARCH_NOTE] if execution.get("capabilities", {}).get("initiative") == PRE_RESEARCH else []
    parts += [f"〔秘书交接〕执行编号 {execution['execution_id']}。",
             f"目标：{handoff.get('objective', '')}", f"预期交付：{handoff.get('expected_outcome', '')}"]
    if folder:
        parts.append(f"你的工作文件放在 {folder}。")
    if handoff.get("background"):
        parts.append(f"背景：{handoff['background']}")
    if purpose and purpose != handoff.get("objective"):
        parts.append(f"本次要求：{purpose}")
    parts.append("先用 get_execution 读取完整交接；关键进展、阻塞和结果用 report_progress 回报。用户可能直接在这个终端里和你讨论。")
    return " ".join(str(part) for part in parts)


def _last_assistant_text(transcript_path) -> str:
    if not isinstance(transcript_path, str):
        return ""
    try:
        lines = Path(transcript_path).read_text(encoding="utf-8").splitlines()[-200:]
    except OSError:
        return ""
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("type") == "assistant":
            content = entry.get("message", {}).get("content")
            texts = [block.get("text", "") for block in content or [] if isinstance(block, dict) and block.get("type") == "text"]
            if any(texts):
                return "\n".join(texts)
    return ""


class SecretaryPolicy(Policy):
    def check(self, context, action, arguments):
        if context.goal_id == "__office__" and context.role != "main":
            return self.deny("The secretary context cannot be used by execution workers")
        if action in SECRETARY_ACTIONS - EXECUTION_ACTIONS and context.role != "main":
            return self.deny("This capability belongs to the secretary")
        if context.goal_id == "__office__" and action not in {"get_overview", "list_items", "get_item", "list_executions", "get_execution", "read_memory"}:
            with self.store.transaction() as db:
                handoff = db.execute("SELECT 1 FROM inbox_events WHERE claimed_by=? AND state='claimed' "
                                     "AND kind='secretary.handoff' AND source='host'", (context.run_id,)).fetchone()
            if handoff:
                return self.deny("The secretary tool handoff is read-only")
        return super().check(context, action, arguments)


class SecretaryCoordinator:
    """The one secretary plus the Host services it relies on: timing, processes, data and authority."""

    def __init__(self, repo, store, policy, decisions, supervisor, artifacts, sources, adapter, clock):
        self.repo, self.store, self.policy = repo, store, policy
        self.decisions, self.supervisor = decisions, supervisor
        self.artifacts, self.sources, self.adapter, self.clock = artifacts, sources, adapter, clock
        from attention.memory import Memory
        self.memory = Memory(artifacts.paths.root_dir, store, repo.ledger)
        if hasattr(adapter, "memory"):
            adapter.memory = self.memory
        self.checkpoints = CheckpointService(store)
        self.timers = TimerService(store, clock)
        self.fetcher = PublicSourceFetcher(policy, self.sources)
        self.worker_tools = WorkerTools(policy, store, artifacts.paths)
        self.supervisor.command_runner = self.worker_tools.commands
        self.dispatcher = HostToolDispatcher(policy, self.handlers())
        self.ledger = Ledger(self.store)
        self.executions = ExecutionRegistry(self.store, self.ledger)
        from attention.goals.initiative import Initiatives
        self.initiatives = Initiatives(self)
        from attention.followups import FollowUps
        self.followups=FollowUps(self)
        from attention.progress_requests import ProgressRequests
        self.progress_requests=ProgressRequests(self)
        self.research = PublicResearch(self.policy, self.sources)
        from attention.runtime.availability import Availability
        self.availability = Availability(self.clock)
        from attention.agents.terminals import TerminalManager
        self.terminals = TerminalManager(self)
        # Can the user's Claude run the secretary? Set by the daemon; None in tests and when not configured.
        self.preflight = None
        self.setup: dict | None = None  # latest check report, shown to the user when something is wrong
        self._setup_recheck_at = 0.0
        self._quick_exits = 0
        # The secretary hit a problem only the user can sort out (signed out, quota, model, policy, or it exits right
        # after starting). Shown with a way to its terminal, where the tool explains itself; cleared by its next good turn.
        # Awake time (see runtime/secretary_status.py) since the secretary's terminal went missing / something started
        # waiting for it without it starting: the badge says the user is needed once either lasts too long.
        self.secretary_missing_since = None
        # A secretary turn failed and none has ended normally since: what it was given is still owed, even a routine
        # check that isn't sent again (see runtime/secretary_status.py).
        self.secretary_failed_unhandled = False
        self.owed_secs = 0.0
        self.terminals.on_turn_end = self._terminal_turn_end
        self.terminals.on_turn_failure = self._terminal_turn_failure
        with self.store.transaction() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO secretary_sessions(secretary_id,engine,updated_at) VALUES ('personal','claude',?)",
                (self.clock.now().isoformat(),),
            )
        self.timers.schedule("__office__", self.clock.now() + timedelta(seconds=PERIODIC_SECONDS), PERIODIC_PURPOSE,
                             PERIODIC_KEY, {"kind": "interval", "seconds": PERIODIC_SECONDS})
        from attention.inspection_schedule import InspectionSchedule
        self.inspection_schedule=InspectionSchedule(self.store,self.clock)
        self.inspection_schedule.reconcile()

    def _observe_model(self, event):
        """A secretary run that ends without any model output means the model could not be reached."""
        if event.payload.get("status") == "success":
            self.availability.record_model_success()
            return
        if event.payload.get("status") == "cancelled":
            return
        with self.store.transaction() as connection:
            answered = connection.execute(
                "SELECT 1 FROM inbox_events WHERE run_id=? AND kind IN ('agent.message','agent.text_delta') LIMIT 1",
                (event.run_id,),
            ).fetchone()
        if answered is None:
            self.availability.record_model_failure()

    @staticmethod
    def _is_periodic(event):
        return event.source == "timer" and event.payload.get("purpose") == PERIODIC_PURPOSE

    async def tick(self):
        from attention.lifecycle import stopped
        if stopped(self) or getattr(self.supervisor,"user_stopping",False):return {"started":[],"waiting":"user_stopped"}
        from attention.agents.connections import drain_local_reports
        await self._recover_item_stops()
        drain_local_reports(self)
        self.followups.enqueue_due()
        self.inspection_schedule.clock=self.clock
        self.inspection_schedule.enqueue_due()
        self.timers.enqueue_due()
        self.terminals.poll()
        await self.progress_requests.deliver()
        await self.supervisor.reconcile()
        if self.terminals.available():
            self._restart_when_idle()
            if await self._setup_ready():
                self._ensure_secretary_terminal()
                await self.initiatives.start_queued()
            self._track_secretary_presence()
            await self.terminals.deliver_queued()
        self.terminals.deliveries.recover({terminal.run_id for terminal in self.terminals.terminals.values() if terminal.alive()})
        self.progress_requests.maintain()
        if getattr(self, "runtime_files", None) is not None:
            self.runtime_files.maintain(self.terminals.terminals.values())
        return await self._advance(self.store.pending())

    async def _setup_ready(self) -> bool:
        """Start the secretary only when the user's Claude can run it; otherwise say why and check again later."""
        if self.preflight is None:
            return True
        now = time.time()
        if self.setup is None or (not self.setup["ok"] and now >= self._setup_recheck_at):
            self.setup = await asyncio.to_thread(self.preflight.check)
            self._setup_recheck_at = now + SETUP_RECHECK_SECONDS
        return bool(self.setup["ok"])

    async def recheck_setup(self) -> dict:
        """The user asked to check again: can the tool be started (command there, recent enough)."""
        from attention.agents.terminals import SECRETARY
        self.setup = await asyncio.to_thread(self.preflight.check) if self.preflight else {"ok": True, "checks": []}
        if self.setup["ok"]:
            self._quick_exits = 0
            self.terminals.last_secretary_start = 0.0
            self.terminals.forget(SECRETARY)
        self._setup_recheck_at = time.time() + SETUP_RECHECK_SECONDS
        return self.setup

    def _note_secretary_exit(self):
        """A secretary that dies right after starting twice in a row needs the user: its terminal shows why."""
        from attention.agents.terminals import SECRETARY
        old = self.terminals.terminals.get(SECRETARY)
        if old is None or old.alive():
            return
        if old.last_activity - old.opened_at >= QUICK_EXIT_SECONDS:
            self._quick_exits = 0
            return
        self._quick_exits += 1   # twice in a row: the badge says it couldn't start (its terminal shows why)

    def _track_secretary_presence(self):
        from attention.agents.terminals import SECRETARY
        from attention.runtime.secretary_status import awake
        if self.terminals.get(SECRETARY) is not None:
            self.secretary_missing_since = None
        elif self.secretary_missing_since is None:
            self.secretary_missing_since = awake(self)

    def _ensure_secretary_terminal(self):
        """The secretary lives in a resident terminal; reopen it (same session) if it exited."""
        from attention.agents.terminals import SECRETARY, secretary_request
        if self.terminals.get(SECRETARY) or time.time() - self.terminals.last_secretary_start < 30:
            return
        self._note_secretary_exit()
        if self.setup is not None and not self.setup["ok"]:
            return
        self._ensure_secretary()
        with self.store.transaction() as connection:
            session = connection.execute("SELECT session_id FROM secretary_sessions WHERE secretary_id='personal'").fetchone()[0]
            busy = connection.execute("SELECT 1 FROM runs WHERE role='main' AND state IN ('queued','running')").fetchone()
        if busy:
            return
        # The secretary runs on the AI tool chosen in Settings. A session belongs to one tool: after a switch it starts
        # fresh there; its tasks, deadlines and memory files live in Attention, not in the conversation.
        tool = self.task_tool()
        if tool != self._secretary_tool():
            session = None
        hooks = True
        if tool == "codex" and not self._codex_hooks_ready():
            if not getattr(self, "_codex_hooks_after_login", False):
                return  # trusting Attention's hooks needs the user (their own unreviewed hooks were listed too)
            hooks = False  # Codex asks the user to sign in first: start so they can, add the hooks afterwards
        self.terminals.last_secretary_start = time.time()
        self.terminals.forget(SECRETARY)
        try:
            request = secretary_request(self, session).model_copy(update={"tool": tool, "hooks": hooks})
            self.terminals.open(SECRETARY, "秘书", request)
            self._set_secretary_tool(tool)
        except (ReservationDenied, PermissionError):
            return  # quota contention / policy denial is not a CLI startup failure
        except (ValueError, OSError):
            return

    def _secretary_tool(self) -> str:
        with self.store.transaction() as connection:
            row = connection.execute("SELECT value_json FROM settings WHERE key='secretary_tool'").fetchone()
        return json.loads(row[0]) if row else "claude"

    def _set_secretary_tool(self, tool):
        with self.store.transaction() as connection:
            previous = connection.execute("SELECT value_json FROM settings WHERE key='secretary_tool'").fetchone()
            if previous and json.loads(previous[0]) != tool:
                events_of(self).record("tool_switch", key="secretary", before=json.loads(previous[0]), after=tool)
                connection.execute("UPDATE inbox_events SET state='ignored' WHERE source='host' "
                                   "AND kind='secretary.handoff' AND state='pending'")
                ident = str(uuid4())
                self.store.ingest(RuntimeEvent(event_id=ident, source="host", source_key="handoff:" + ident,
                                              kind="secretary.handoff", goal_id="__office__", payload={"tool": tool},
                                              created_at=self.clock.now()), ActorContext(kind="host", actor_id="secretary"))
                connection.execute("UPDATE secretary_sessions SET session_id=NULL WHERE secretary_id='personal'")
            connection.execute("INSERT INTO settings(key,value_json) VALUES ('secretary_tool',?) "
                               "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json", (encode(tool),))

    def _codex_hooks_ready(self) -> bool:
        """Before the secretary first runs on Codex: have Codex trust Attention's own hooks, once (see codex.trust_own_hooks).
        When the user's own unreviewed hooks are listed too, the choice is theirs: say so on the setup screen."""
        from attention.agents import codex
        from attention.i18n import tr
        command = str(codex.hook_wrapper(self.artifacts.paths.root_dir))
        with self.store.transaction() as connection:
            row = connection.execute("SELECT value_json FROM settings WHERE key='codex_hooks_trusted'").fetchone()
        if row and json.loads(row[0]) == command:
            return True   # trusted before (Codex remembers it by command); if the user revoked it, the menu shows in the tab
        user = getattr(self.adapter, "user_claude", None)
        env = user.environment() if user is not None else dict(os.environ)
        cli = codex.find(env)
        if cli is None:
            return False
        workspace = self.artifacts.paths.workspace_root()
        workspace.mkdir(parents=True, exist_ok=True, mode=0o700)
        state = codex.trust_own_hooks(cli, workspace, Path(command), env)
        if state == "trusted":
            with self.store.transaction() as connection:
                connection.execute("INSERT INTO settings(key,value_json) VALUES ('codex_hooks_trusted',?) "
                                   "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json", (encode(command),))
        self._codex_hooks_after_login = state == "needs_login"
        if state == "needs_user":
            self.setup = {"ok": False, "checks": [], "summary": tr("Codex 需要你确认一次钩子"),
                          "fix": tr("你的 Codex 里还有没审核过的钩子。在终端运行 `codex`，在「Hooks need review」里审核后点「重新检查」。"),
                          "checked_at": self.clock.now().isoformat()}
        return state == "trusted"

    def _terminal_turn_failure(self, terminal, text):
        from attention.agents.terminals import SECRETARY
        if terminal.key == SECRETARY:
            self.secretary_failed_unhandled = True

    def secretary_owes(self) -> bool:
        """Is something for the secretary not yet handled: waiting to go in, or given to a turn that failed."""
        if self.secretary_failed_unhandled:
            return True
        tool = self._secretary_tool()
        blocked = self._blocked_inputs()
        for event in self.store.pending():
            if event.event_id in blocked:
                continue   # waiting on the user's decision, not on the secretary
            if event.source in {"user", "timer"} or (event.source == "host" and event.kind in SECRETARY_HOST_EVENTS):
                return True
            if event.source == "host" and event.kind == "secretary.handoff" and event.payload.get("tool") == tool:
                return True
        return False

    def _terminal_turn_end(self, terminal, payload):
        """An executor tab finished a turn: tell the secretary, with the executor's own last words."""
        from attention.agents.terminals import SECRETARY
        if terminal.key == SECRETARY:
            self._quick_exits = 0
            self.secretary_failed_unhandled = False
            self.availability.record_reachable()   # it just answered: the network and model are fine
        if terminal.role == "user":
            # A session the user took over for a task: it has no reporting tools, so its turns are reported here.
            with self.store.transaction() as connection:
                row = connection.execute("SELECT execution_id FROM executions WHERE execution_id=?", (terminal.key,)).fetchone()
        elif terminal.role == "worker":
            with self.store.transaction() as connection:
                row = connection.execute("SELECT execution_id FROM executions WHERE goal_id=?", (terminal.request.goal_id,)).fetchone()
        else:
            return
        if not row:
            return
        execution = self.executions.get(row[0])
        if execution["state"] in {"stopped", "accepted"}:
            return
        summary = _last_assistant_text(payload.get("transcript_path")) or "The execution finished a turn; see its terminal for details."
        self.executions.receive(row[0], {
            "event_key": "turn:" + terminal.run_id + ":" + str(terminal.turns),
            "sequence": execution["last_sequence"] + 1, "kind": "turn_completed",
            "summary": summary[:12000], "occurred_at": self.clock.now().isoformat(),
        })
        if terminal.session_id:
            with self.store.transaction() as connection:
                connection.execute("UPDATE executions SET locator_json=? WHERE execution_id=?",
                                   (encode({**execution["locator"], "session_id": terminal.session_id}), row[0]))

    def handlers(self):
        return {
            "get_overview": self._secretary_overview, "get_goal": self._goal,
            "save_checkpoint": self._secretary_checkpoint,
            "read_memory": self._read_memory, "write_memory": self._write_memory,
            "dispatch_worker": self._dispatch, "call_registered_agent": self._call_registered,
            "save_draft": self._save_draft,
            "read_file": self.worker_tools.read_file, "write_file": self.worker_tools.write_file,
            "run_command": self.worker_tools.run_command,
            "read_source": self._read_source, "fetch_source": self._fetch_source,
            "read_artifact": self._read_artifact,
            "list_items": self._list_items, "get_item": self._get_item,
            "create_item": self._create_item, "update_item": self._update_item, "create_line": self._create_line,
            "request_delete_item": self._request_delete_item,
            "search_knowledge": self._search_knowledge, "save_knowledge": self._save_knowledge,
            "search_public": self._search_public, "fetch_public": self._fetch_public,
            "create_execution": self._create_execution, "continue_execution": self._continue_execution,
            "get_execution": self._get_execution, "list_executions": self._list_executions,
            "close_execution": self._close_execution, "link_session": self._link_session,
            "move_task_to_tool": self._move_task_to_tool,
            "offer_first_step": self._offer_first_step, "decline_first_step": self._decline_first_step,
            "report_progress": self._report_progress,
            "publish_home": self._publish_home, "request_decision": self._item_decision,
            "close_question": self._close_question,
            "read_input": self._read_input,
            "read_execution_artifact": self._read_execution_artifact,
            "list_capabilities": self._list_capabilities, "install_skill": self._install_skill,
            "install_mcp_server": self._install_mcp_server, "remove_capability": self._remove_capability,
            "set_internal_followup":self._set_internal_followup, "cancel_internal_followup":self._cancel_internal_followup,
            "request_execution_progress":self._request_execution_progress,"reply_execution_progress":self._reply_execution_progress,
            "sync_execution_status":self._sync_execution_status,
        }

    def _request_execution_progress(self,context,execution_id:str,purpose:str,request_key:str):
        """Ask a live managed executor a bounded progress question; stable request_key dedupes. Never starts a missing/stopped session."""
        return self.progress_requests.ask(context,execution_id,purpose,request_key)

    def _reply_execution_progress(self,context,request_id:str,kind:Literal["milestone","blocked","decision_needed","result_ready"],summary:str,next_action:str="",evidence:list[str]|None=None):
        """Reply to a secretary progress request in this exact run/generation. Not user acceptance or new task authority."""
        return self.progress_requests.reply(context,request_id,kind,summary,next_action,evidence)

    # ---- who started an executor's current turn ------------------------------------------------------------
    # User 2026-12-14: after taking over a task and talking with its executor for an hour, the item still sat on the
    # home page as "result ready". A result the user is reading in the task's own terminal isn't waiting for them.
    def turn_started(self, execution_id: str, by_user: bool) -> None:
        key = "user_turn:" + execution_id
        with self.store.transaction() as connection:
            if by_user:
                connection.execute("INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                                   (key, encode({"at": self.clock.now().isoformat()})))
            else:
                connection.execute("DELETE FROM settings WHERE key=?", (key,))
        if not by_user:
            return
        try:
            item_id = self.executions.get(execution_id)["item_id"]
            with self.store.transaction() as connection:
                record = self.ledger.record(item_id)
                if not record["archived"] and record["data"].get("stage") == "result_ready":
                    self.ledger._write(connection, item_id, "items", {**record["data"], "stage": "in_progress"},
                                       ActorContext(kind="host", actor_id="user-took-up"), [], kind="user_took_up")
        except (ValueError, KeyError, TypeError):
            pass

    def user_turn(self, execution_id: str) -> bool:
        """The executor's latest turn was started by the user typing in its terminal (not by the Host)."""
        with self.store.transaction() as connection:
            return connection.execute("SELECT 1 FROM settings WHERE key=?", ("user_turn:" + execution_id,)).fetchone() is not None

    def _sync_execution_status(self,context,execution_id:str,report_id:str):
        """Update task status/summary from the latest single-executor report with provenance. Never marks completed or overrides user stop."""
        return self.progress_requests.sync_status(context,execution_id,report_id)

    def _set_internal_followup(self,context,item_id:str,due_at:datetime,purpose:str):
        """Set or replace one internal item follow-up using an aware ISO time. Does not authorize any external action."""
        return self.followups.set(item_id,due_at,purpose,self._actor(context))

    def _cancel_internal_followup(self,context,item_id:str):
        """Cancel an item's internal follow-up, without touching user input or in-flight work."""
        return self.followups.cancel(item_id,self._actor(context))

    # ---- the secretary's own Skills and MCP servers (changed only on the user's word) ------------------------
    def _kit(self):
        kit = getattr(self, "kit", None)
        if kit is None:
            raise ValueError("Skill and MCP settings are not available in this setup")
        return kit

    def _list_capabilities(self, context):
        """Your Skills and MCP servers, plus Skills/MCP in the user's own setup that you could add (Skills
        from the tool you run on: Claude Code or Codex)."""
        listing = self._kit().listing(self.task_tool())
        return {**listing, "addable": {"skills": [{k: s[k] for k in ("kind", "id", "name", "description")} for s in listing["addable"]["skills"]],
                                       "mcp": listing["addable"]["mcp"]}}

    def _install_skill(self, context, source_refs: list[str], folder: str | None = None, from_claude: str | None = None):
        """Add a Skill to yourself because the user asked you to. Either `folder`: a folder you prepared that contains
        SKILL.md (it is copied into Attention and works on Claude Code and Codex), or `from_claude`: the id of a Skill
        or plugin from the user's own setup for the tool you run on (see list_capabilities "addable"). Cite the user's own message asking for it in source_refs. It takes effect after your
        current turn: the Host restarts you once you are idle, in the same session."""
        self.ledger._require_user_word(source_refs, "add a Skill")
        kit, tool = self._kit(), self.task_tool()
        if from_claude:
            addable = kit.listing(tool)["addable"]["skills"] + kit.listing(tool)["skills"]
            kind = next((s["kind"] for s in addable if s["id"] == from_claude and not s.get("missing")), None)
            if kind is None:
                raise ValueError(f"No such Skill or plugin in the user's {self.TOOL_NAMES.get(tool, tool)}")
            kit.add(kind, from_claude, tool)
            name = from_claude
        elif folder:
            name = kit.install_skill(Path(folder))
        else:
            raise ValueError("Give folder or from_claude")
        self._restart_secretary_later()
        return {"added": name, "effective": "after this turn"}

    def _install_mcp_server(self, context, name: str, source_refs: list[str], server: dict | None = None,
                            from_claude: str | None = None):
        """Add an MCP server to yourself because the user asked you to: `server` is its Claude Code style config
        ({"command":..., "args":[...], "env":{...}} or {"type":"http","url":...}), or `from_claude` names one from the
        user's own Claude. Cite the user's own message in source_refs. Outward actions through it still need the
        user's authorization. Takes effect after your current turn."""
        self.ledger._require_user_word(source_refs, "add an MCP server")
        kit = self._kit()
        if from_claude:
            kit.add_from_claude("mcp", from_claude)
        elif server is not None:
            kit.install_mcp(name, server)
        else:
            raise ValueError("Give server or from_claude")
        self._restart_secretary_later()
        return {"added": from_claude or name, "effective": "after this turn"}

    def _remove_capability(self, context, kind: Literal["skill", "plugin", "mcp"], id: str, source_refs: list[str]):
        """Remove one of your Skills, plugins or MCP servers because the user asked you to (cite their message)."""
        self.ledger._require_user_word(source_refs, "remove a Skill or MCP server")
        self._kit().remove(kind, id, self.task_tool())
        self._restart_secretary_later()
        return {"removed": id, "effective": "after this turn"}

    def _request_delete_item(self, context, item_id: str, source_refs: list[str]):
        """The user asked to delete an item: a confirmation opens in their window (cite their message). You cannot
        delete; the item is deleted for good only if they click 彻底删除 in it."""
        from attention.business.deletion import request_delete
        return request_delete(self, item_id, source_refs)

    def _restart_secretary_later(self):
        """Skills and MCP servers load when Claude starts: restart the secretary (same session) once it is idle."""
        self._restart_pending = True

    def secretary_busy(self) -> bool:
        """The secretary is in the middle of something (a turn, queued messages, the user typing to it)."""
        from attention.agents.terminals import SECRETARY
        terminal = self.terminals.get(SECRETARY) if getattr(self, "terminals", None) is not None else None
        if terminal is None or not terminal.alive():
            return False
        resting = terminal.idle or not terminal.prompted   # a fresh session waiting for its first message is idle too
        return not (resting and not terminal.queue and not terminal.inflight and not terminal.awaiting_submit
                    and not terminal.user_draft_pending)

    def _restart_when_idle(self):
        from attention.agents.terminals import SECRETARY
        terminal = self.terminals.get(SECRETARY)
        if (getattr(self, "_codex_hooks_after_login", False) and terminal is not None and terminal.tool == "codex"
                and not terminal.codex_hooks and terminal.signed_in_here):
            # The user just signed in to Codex in the secretary's tab: now Attention's hooks can be trusted and added.
            self._codex_hooks_after_login = False
            self._restart_pending = True
        if not getattr(self, "_restart_pending", False):
            return
        if terminal is None:
            self._restart_pending = False
            return
        if not (terminal.idle and not terminal.queue and not terminal.inflight and not terminal.awaiting_submit
                and not terminal.user_draft_pending and not terminal.awaiting_trust and not getattr(terminal, "awaiting_login", False)
                and time.time() - terminal.last_user_input > self.terminals.close_grace / 4):
            return
        self._restart_pending = False
        terminal.opened_at = 0.0  # a deliberate restart, not a failed start
        try:
            terminal.process.terminate()
        except OSError:
            pass
        self.terminals.last_secretary_start = 0.0

    @staticmethod
    def _actor(context):
        return ActorContext(kind=context.role, actor_id=context.actor_id, run_id=context.run_id)

    def _contract(self, goal_id):
        with self.store.transaction() as connection:
            row = connection.execute("SELECT * FROM goal_contracts WHERE goal_id=?", (goal_id,)).fetchone()
        if row is None:
            raise ValueError("Unknown goal")
        return GoalContract.model_validate({**json.loads(row["contract_json"]), "activation_state": row["state"]}), row

    def _goal(self, context):
        contract, row = self._contract(context.goal_id)
        return {"contract": contract.model_dump(mode="json"), "task": self.repo.ledger.item(contract.task_id) if contract.task_id != "__office__" else None,
                "checkpoint": self.checkpoints.load(context.goal_id), "fence": row["fence"]}

    async def _dispatch(self, context, purpose: str, profile_id: str | None = None):
        with self.store.transaction() as connection:
            grant = connection.execute("SELECT scope_json FROM task_grants WHERE grant_id=?", (context.grant_id,)).fetchone()
            parent = connection.execute("SELECT profile_id FROM runs WHERE run_id=?", (context.run_id,)).fetchone()
        scope = json.loads(grant[0])
        if not scope["write_roots"]:
            raise ValueError("Worker workspace scope has not been approved")
        ident = "worker-" + str(uuid4())
        self._contract(context.goal_id)  # unknown goals fail before a worker folder exists
        path = Path(scope["write_roots"][0]) / "workers" / ident
        path.mkdir(parents=True, mode=0o700)
        request = RunRequest(run_id=str(uuid4()), goal_id=context.goal_id, role="worker", worker_id=ident,
                             parent_run_id=context.run_id, session_id=None, cwd=path, grant_id=context.grant_id,
                             fence=context.fence, input_event_ids=[], purpose=purpose, profile_id=profile_id or parent[0])
        run_id = await self.supervisor.start(request)
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO worker_profiles(profile_id,engine,public_config_json,owned_workspace) VALUES (?,?,?,?)",
                               (ident, "claude", encode({"goal_id": context.goal_id, "grant_id": context.grant_id, "connection_profile_id": profile_id or parent[0]}), str(path)))
        return {"worker_id": ident, "run_id": run_id, "status": "started"}

    async def _call_registered(self, context, agent_id: str, purpose: str):
        with self.store.transaction() as connection:
            worker = connection.execute("SELECT * FROM worker_profiles WHERE profile_id=?", (agent_id,)).fetchone()
        if worker is None or json.loads(worker["public_config_json"])["goal_id"] != context.goal_id:
            raise ValueError("Agent is not registered for this goal")
        request = RunRequest(run_id=str(uuid4()), goal_id=context.goal_id, role="worker", worker_id=agent_id,
                             parent_run_id=context.run_id, session_id=worker["session_id"], cwd=Path(worker["owned_workspace"]),
                             grant_id=context.grant_id, fence=context.fence, input_event_ids=[], purpose=purpose,
                             profile_id=json.loads(worker["public_config_json"]).get("connection_profile_id", "current"))
        return {"run_id": await self.supervisor.start(request), "worker_id": agent_id}

    def _save_draft(self, context, content: str, source_refs: list[str] | None = None, kind="report"):
        artifact = self.artifacts.save(context.goal_id, context.run_id, content.encode(), kind, source_refs or [])
        checkpoint = self.checkpoints.load(context.goal_id) or {}
        self.checkpoints.save(context.goal_id, context.fence, {**checkpoint, "latest_artifact_id": artifact.artifact_id})
        return artifact.model_dump(mode="json")

    def _read_artifact(self, context, artifact_id: str,
                       offset: Annotated[int, Field(ge=0, strict=True)] = 0,
                       limit: Annotated[int, Field(ge=1, le=8000, strict=True)] = 6000):
        """Read an immutable artifact owned by this Goal without raw filesystem access."""
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 8000:
            raise ValueError("Invalid artifact page offset or limit")
        artifact = self.artifacts.get(artifact_id, context)
        body = artifact.path.read_text(encoding="utf-8")
        if offset > len(body):
            raise ValueError("Artifact offset exceeds content")
        end = min(len(body), offset + limit)
        return {"artifact_id": artifact.artifact_id, "body": body[offset:end], "total_chars": len(body), "next_offset": end if end < len(body) else None,
                "sha256": artifact.sha256, "source_refs": artifact.source_refs, "validation": artifact.validation, "untrusted": True}

    async def _fetch_source(self, context, url: str):
        source_id = await asyncio.to_thread(self.fetcher.fetch, context, url)
        return {"source_id": source_id, "capture": "text", "untrusted": True}

    def _read_source(self, context, source_id: str,
                     offset: Annotated[int, Field(ge=0, strict=True)] = 0,
                     limit: Annotated[int, Field(ge=1, le=8000, strict=True)] = 6000,
                     view: Literal["readable", "raw"] = "readable"):
        """Read a bounded source page; follow next_offset for the same view. raw keeps exact captured bytes/text."""
        return self.sources.read_page(source_id, context, offset, limit, view)

    def _secretary_overview(self, context):
        """Read high-level current work; detailed execution history stays in its workspace."""
        with self.store.transaction() as connection:
            decisions = [dict(row) for row in connection.execute(
                "SELECT d.decision_id,d.goal_id,d.question,d.state,s.item_id FROM decisions d "
                "LEFT JOIN secretary_decisions s USING(decision_id) WHERE d.state='pending'"
            )]
            # An executor's question closed by the user's answer: the secretary still has to pass that answer on.
            answered = [dict(row) for row in connection.execute(
                "SELECT d.question,d.answer_json,e.execution_id AS asked_by_execution FROM decisions d "
                "JOIN executions e ON e.goal_id=d.goal_id WHERE d.state='resolved' AND d.resolved_at>=? "
                "ORDER BY d.resolved_at DESC LIMIT 10", ((self.clock.now() - timedelta(days=1)).isoformat(),))]
        for entry in answered:
            entry["answer"] = json.loads(entry.pop("answer_json")).get("text", "")
        for decision in decisions:
            asked_by = self._asking_execution(decision.pop("goal_id"))
            if asked_by:
                decision["asked_by_execution"] = asked_by
        return {
            "inspection_facts":__import__("attention.inspection",fromlist=["InspectionSnapshot"]).InspectionSnapshot(self).build(),
            "work": self.ledger.list_items(limit=60), "decisions": decisions, "answered_executor_questions": answered,
            "lines": self.ledger.structure()["workstreams"],   # an item's project_id is one of these
            "executions": [{key: value for key, value in execution.items() if key != "handoff"}
                           for execution in self.executions.list(limit=50)],
        }

    def _secretary_checkpoint(self, context, checkpoint: dict):
        """Save compact durable context; never rely only on a model session's memory."""
        if len(encode(checkpoint)) > 40000:
            raise ValueError("Checkpoint must be a bounded high-level summary")
        self.checkpoints.save(context.goal_id, context.fence, checkpoint)
        return {"saved": True}

    def _memory_file(self, context, file: str) -> str:
        """Which file a session means: a task session only has its own item's."""
        from attention.memory import LIMITS
        if context.role == "worker":
            return self.executions.get(context.goal_id)["item_id"]
        file = file.removesuffix(".md")
        return file if file in LIMITS else self.ledger.item(file)["id"]

    def _read_memory(self, context, file: str = "now"):
        """Read a memory file and its version. The secretary: "now", "about-me", or an item ID for what the user decided
        and what was found out about that item. A task session always gets its own item's file, whatever it passes."""
        return self.memory.read(self._memory_file(context, file))

    def _write_memory(self, context, text: str, version: str = "", file: str = "now"):
        """Replace a memory file with `text` (the whole new file, short Markdown lines). `version` comes from read_memory;
        leave it empty only for a file that doesn't exist yet. `file` as in read_memory. Limits: now 20 lines, about-me
        30, an item 15. In an item's file, every line under 「## 你定的」 ends with the user's exact words in 「」."""
        return self.memory.write(self._memory_file(context, file), text, version)

    def _list_items(self, context, query: str = "", limit: int = 40, offset: int = 0, snapshot: str | None = None):
        """Find saved work in revision-bound pages; totals and omitted inspection facts are explicit."""
        return self.ledger.list_items(query, limit, offset, snapshot)

    def _get_item(self, context, item_id: str):
        """Read an item's current understanding and key evolution with provenance."""
        return {"item": self.ledger.item(item_id), "history": self.ledger.history(item_id, limit=15),
                "memory": self.memory.read(item_id),
                "workspace_choice":self.ledger.item(item_id).get("workspace_choice","existing" if self.ledger.item(item_id).get("project_dir") else "undecided"),
                "executions": self.executions.list(item_id)}

    def _read_input(self, context, event_id: str,
                    offset: Annotated[int, Field(ge=0, strict=True)] = 0,
                    limit: Annotated[int, Field(ge=1, le=8000, strict=True)] = 6000):
        """Read an original user message by input event ID — one sent from the app or typed in a terminal. "latest" reads
        the user's most recent message and returns its ID (use it as confirmed_by right after they approve a draft).
        Web captures use read_source instead."""
        user_message = "source='user' AND actor_kind='user' AND kind IN ('user.typed','user.message')"
        with self.store.transaction() as connection:
            if event_id == "latest":
                row = connection.execute(f"SELECT event_id,payload_json,created_at FROM inbox_events WHERE {user_message} "
                                         "ORDER BY rowid DESC LIMIT 1").fetchone()
            else:
                row = connection.execute(f"SELECT event_id,payload_json,created_at FROM inbox_events WHERE event_id=? AND {user_message}",
                                         (event_id,)).fetchone()
        if not row:
            raise ValueError("This ID is not a stored user input")
        event_id = row["event_id"]
        text = json.loads(row["payload_json"])["text"]
        if offset > len(text):
            raise ValueError("Input offset exceeds content")
        end = min(len(text), offset + limit)
        # The secretary reads a message to cite it when acting on it: the moment to see that it also answers a question
        # still open. Told only in its instructions, it recorded the answer and left the card open.
        from attention.goals.decisions import open_when_said
        still_open = open_when_said(self.store, row["created_at"])[:20]
        return {"event_id": event_id, "text": text[offset:end], "total_chars": len(text),
                "next_offset": end if end < len(text) else None,
                **({"still_open": {"questions": still_open, "note": "The user has not answered these questions yet. If "
                                   "this message answers one, also close it with close_question; leave the others open."}}
                   if still_open else {})}

    def _create_item(self, context, fields: dict, source_refs: list[str], confirmed_by: str):
        """Add a new item to the user's list, only after the user approved it (follow the attention-intake Skill:
        check for a similar item, ask what's missing, show the draft). `confirmed_by` is the ID of the user's own
        message approving that draft, or telling you to just add it ("直接记" / "先记下")."""
        try:
            self.ledger._require_user_word([confirmed_by], "add an item")
        except PermissionError as error:
            raise PermissionError("New items need the user's approval of a draft first (see the attention-intake "
                                  "Skill): show them what you would add and wait for their answer. "
                                  + str(error).replace("as a source_ref", "as confirmed_by")) from None
        refs = list(dict.fromkeys([*source_refs, confirmed_by]))
        return self.ledger.create_item(fields, self._actor(context), refs, user_approved=True)

    def _create_line(self, context, title: str, confirmed_by: str):
        """Add a line (an area of work such as 工作, 创业 or NIW) to group items under, after the user agreed to it in
        an item draft (follow the attention-intake Skill). `confirmed_by` is the ID of that message of theirs. An
        existing line with the same title is returned instead of a duplicate. Then pass its id as the item's project_id."""
        return self.ledger.create_line(title, self._actor(context), [confirmed_by])

    async def _update_item(self, context, item_id: str, fields: dict, expected_revision: int, source_refs: list[str]):
        """Update high-level understanding and next action with optimistic version checking."""
        actor = self._actor(context)
        item = self.ledger.update_item(item_id, fields, expected_revision, actor, source_refs)
        if item["stage"] in {"cancelled", "completed"} or item["capture_only"]:
            await self.stop_item_executions(item_id, actor)
        return item

    async def _recover_item_stops(self):
        with self.store.transaction() as connection:
            rows = connection.execute("SELECT value_json FROM settings WHERE key LIKE 'pending_item_stop:%'").fetchall()
        for row in rows:
            value = json.loads(row[0])
            await self.stop_item_executions(value["item_id"], ActorContext(kind="host", actor_id="item-stop-recovery"))

    async def stop_item_executions(self, item_id, actor):
        with self.store.transaction() as connection:
            pending = connection.execute("SELECT 1 FROM settings WHERE key=?", ("pending_item_stop:" + item_id,)).fetchone()
        for execution in self.executions.iter_all(item_id):
            TaskMessages(self.store).clear(execution["execution_id"])
            if execution["state"] == "accepted" or (execution["state"] == "stopped" and not pending):
                continue
            self.executions.revoke(execution["execution_id"], actor)
            self.terminals.stop(execution["execution_id"])
            if execution["goal_id"]:
                _, goal = self._contract(execution["goal_id"])
                if goal["state"] == "active":
                    await self.supervisor.pause_goal(execution["goal_id"])
        with self.store.transaction() as connection:
            connection.execute("DELETE FROM settings WHERE key=?", ("pending_item_stop:" + item_id,))

    def _search_knowledge(self, context, query: str = "", limit: int = 10):
        """Retrieve relevant personal/project knowledge instead of replaying all conversations."""
        return {"records": self.ledger.search_knowledge(query, limit)}

    def _save_knowledge(self, context, title: str, content: str,
                        domain: Literal["personal", "project", "decision", "research"],
                        source_refs: list[str], record_id: str | None = None, expected_revision: int | None = None):
        """Save durable knowledge. Use personal for preferences; project, decision and research are the other domains."""
        return self.ledger.save_knowledge(
            title, content, domain, source_refs, self._actor(context), record_id, expected_revision
        )

    async def _search_public(self, context, query: str, limit: int = 8):
        """Search current public sources. Queries must omit private or unnecessary personal context."""
        return await asyncio.to_thread(self.research.search, context, query, limit)

    async def _fetch_public(self, context, url: str):
        """Read a public web page with no login, private-network access or ambient credentials."""
        source_id = await asyncio.to_thread(self.research.fetch, context, url)
        return self.sources.read_page(source_id, context)

    async def _create_execution(self, context, item_id: str, objective: str,
                                expected_outcome: str, tool: Literal["claude", "codex", "cursor", "gemini", "other"] = "claude",
                                mode: Literal["managed", "external"] = "managed", requested_by: str | None = None):
        """Hand complex work to an independent session, retaining only high-level tracking.
        A task keeps one managed execution session: a new request for the same task continues that session.
        requested_by: the ID of the user's own message asking for this work (including their yes to a first step you
        offered). Without it this is your own initiative: don't start work that way; offer the first step and wait for
        the user's yes (attention-dispatch Skill). The Host still limits it to first-round research of an item not
        started yet, no project folder, no session yet, and queues it over capacity."""
        events_of(self).record("execution_request", item=item_id, asked="user" if requested_by else "initiative")
        if requested_by is not None:
            self.ledger._require_user_word([requested_by], "ask for this work")
        elif mode == "managed":
            return await self._start_initiative(context, item_id, objective, expected_outcome)
        carried = ""
        if mode == "managed":
            session, carried = self._current_session(item_id, self._actor(context))
            if session is None and not carried and self._task_session(item_id, include_stopped=True) is not None:
                raise PermissionError("The user stopped this task's session. Ask them before continuing; "
                                      "they can continue it with 去推进 in the task's details.")
            if session is not None:
                try:
                    self._require_tool(session)
                except ToolUnavailable as gone:
                    raise PermissionError(
                        f"This task's session runs on {self.TOOL_NAMES[gone.tool]}, which isn't available on the user's "
                        "computer now. Don't switch tools yourself: ask the user whether to continue it with "
                        f"{self.TOOL_NAMES[gone.other]}" + ("" if gone.other_available else " (also not available now)") +
                        ". If they agree in their own words, call move_task_to_tool citing that message.") from None
                purpose = f"{objective}\n预期交付：{expected_outcome}"
                if session["capabilities"].get("user_session"):
                    self._message_user_session(session, purpose)
                    return {"execution": self.executions.get(session["execution_id"]), "reused": True, "user_session": True}
                run_id = await self._launch_execution(session, purpose)
                return {"execution": self.executions.get(session["execution_id"]), "run_id": run_id, "reused": True}
            if carried:
                objective = objective + "\n\n" + carried
        if mode == "managed":
            tool = self.task_tool()  # a new task session uses the tool chosen in Settings
        execution = self.executions.create(item_id, objective, expected_outcome, self._actor(context), tool, mode)
        if not execution.pop("created", False):
            return {"execution": execution, "existing": True,
                    "next": "Use continue_execution for a deliberate follow-up; no duplicate was started."}
        if mode == "managed":
            try:
                run_id = await self._launch_execution(execution, objective, fresh=True)
            except Exception:
                with self.store.transaction() as connection:
                    connection.execute(
                        "UPDATE executions SET state='blocked',summary=? WHERE execution_id=?",
                        ("Execution could not start; inspect runtime capacity or connection.", execution["execution_id"]),
                    )
                raise
            return {"execution": self.executions.get(execution["execution_id"]), "run_id": run_id}
        return {"execution": execution, "next": "User selects the external workspace and connects the scoped reporter."}

    async def _start_initiative(self, context, item_id, objective, expected_outcome):
        """The secretary's own pre-research: checked against its limits, queued when its workers are busy."""
        from attention.goals.initiative import PRE_RESEARCH
        self.initiatives.check(item_id, PRE_RESEARCH)
        execution = self.executions.create(item_id, objective, expected_outcome, self._actor(context), self.task_tool(), "managed")
        execution.pop("created", None)
        self.initiatives._update(execution, initiative=PRE_RESEARCH)
        if not self.initiatives.has_room():
            position = self.initiatives.enqueue(execution)
            return {"execution": self.executions.get(execution["execution_id"]), "queued": True, "position": position,
                    "next": "Your workers are busy; this research starts automatically when one is free."}
        execution = self.executions.get(execution["execution_id"])
        try:
            run_id = await self._launch_execution(execution, objective, fresh=True)
        except Exception:
            with self.store.transaction() as connection:
                connection.execute("UPDATE executions SET state='blocked',summary=? WHERE execution_id=?",
                                   ("Execution could not start; inspect runtime capacity or connection.", execution["execution_id"]))
            raise
        return {"execution": self.executions.get(execution["execution_id"]), "run_id": run_id, "initiative": PRE_RESEARCH}

    # ---- one session per task -------------------------------------------------------------------------------
    def _task_session(self, item_id, include_stopped=False):
        """The one session this task has: the newest execution that isn't stopped, managed or the user's own.
        With include_stopped, a session the user stopped (not one that was replaced) also counts."""
        current = None
        for execution in self.executions.iter_all(item_id):
            if execution["locator"].get("retired"):
                continue
            if execution["state"] == "stopped" and not include_stopped:
                continue
            if execution["mode"] == "managed" or execution["capabilities"].get("user_session"):
                current = execution
        return current

    def task_session_info(self, item_id):
        """For the task details: which session is the task's, so the user can see and copy its ID."""
        session = self._task_session(item_id, include_stopped=True)
        if session is None:
            return None
        return {"execution_id": session["execution_id"], "session_id": session["locator"].get("session_id"), "tool": session["tool"],
                "state": session["state"], "project": bool(session["locator"].get("project")),
                "user_session": bool(session["capabilities"].get("user_session")),
                "open": bool(self.terminals.get(session["execution_id"]))}

    def _retire_sessions(self, item_id, actor, keep=None):
        """A task keeps only one session: stop the others (their transcripts stay; they are no longer the task's)."""
        for execution in self.executions.iter_all(item_id):
            if execution["execution_id"] != keep:
                TaskMessages(self.store).clear(execution["execution_id"])
            if execution["execution_id"] == keep or execution["state"] in {"stopped", "accepted"}:
                continue
            if execution["mode"] == "managed" or execution["capabilities"].get("user_session"):
                self.terminals.stop(execution["execution_id"])
                with self.store.transaction() as connection:  # replaced, not merely stopped: never revived
                    connection.execute("UPDATE executions SET state='stopped',locator_json=?,updated_at=? WHERE execution_id=?",
                                       (encode({**execution["locator"], "retired": True}), self.clock.now().isoformat(), execution["execution_id"]))

    def _current_session(self, item_id, actor):
        """The task's session, unless the task has since got a project folder and its session is not there: then the
        old one is retired and its progress is returned so the new session in the project can start from it."""
        session = self._task_session(item_id)
        project = self.ledger.item(item_id).get("project_dir")
        if (session is not None and project and not session["capabilities"].get("user_session")
                and not session["locator"].get("project")):
            reports = [report.get("summary", "") for report in self.executions.reports(session["execution_id"], limit=3)]
            progress = "\n".join(text for text in [session.get("summary") or "", *reports] if text)[:4000]
            waiting = missed(TaskMessages(self.store).waiting(session["execution_id"]))
            progress = "\n\n".join(text for text in [progress, waiting] if text)
            self._retire_sessions(item_id, actor)
            return None, ("此前在 Attention 工作目录里的进展：\n" + progress) if progress else ""
        return session, ""

    def _user_session_reporting(self, execution, actor=None):
        """Attention's reporting tool for a session the user took over, so it can tell the secretary about milestones.
        Access is issued or renewed only when the user opens the session themself; otherwise an unexpired one is reused."""
        from attention.agents.connections import connection_kit, load_config
        ident = execution["execution_id"]
        directory = self.artifacts.paths.root_dir.resolve() / "runtime" / "reporting" / ident
        try:
            if actor is not None and actor.kind == "user":
                return Path(connection_kit(self, ident, actor)["mcp_path"])
            config = load_config(directory / "reporter.json")
            if self.executions.authenticate(config["token"]) == ident and (directory / "mcp.json").is_file():
                return directory / "mcp.json"
        except (OSError, ValueError, KeyError, PermissionError):
            pass
        return None

    def _open_user_session(self, execution, actor=None):
        was_open = self.terminals.get(execution["execution_id"]) is not None
        self.terminals.open_user_session(execution["execution_id"], execution["handoff"].get("title") or "会话",
                                         execution["locator"]["session_id"], execution["locator"]["workspace"],
                                         reporting=self._user_session_reporting(execution, actor))
        waiting = [] if was_open else TaskMessages(self.store).waiting(execution["execution_id"])
        if waiting:   # handed over before Attention last stopped, never typed in
            self._queue_for_user_session(execution, missed(waiting), [message["id"] for message in waiting])

    def _message_user_session(self, execution, purpose):
        """Send a secretary instruction into the user's own session for this task (opened with their config)."""
        if not self.terminals.get(execution["execution_id"]):
            self._open_user_session(execution)
        self._queue_for_user_session(execution, purpose, [TaskMessages(self.store).save(execution["execution_id"], purpose)])

    def _queue_for_user_session(self, execution, text, ids):
        from attention.i18n import tr
        line = "📋 " + tr("秘书：") + (execution["handoff"].get("title") or "")[:30]
        self.terminals.get(execution["execution_id"]).queue.append(TaskMessage.of(line, EXECUTOR_NOTE + "\n" + text, ids))

    # ---- which CLI runs new task sessions ----------------------------------------------------------------------
    def recheck_tools(self) -> dict:
        from attention.agents import tool_health
        user = getattr(self.adapter, "user_claude", None)
        if user is not None:
            user.refresh()
        tool_health.forget()
        return self.tools_available()

    def tools_available(self) -> dict:
        """Which of the user's CLIs can start a task session right now (from their Terminal's PATH): found, and
        `--version` answers — a broken install counts as unavailable, the same as a missing one."""
        from attention.agents import codex, tool_health
        user = getattr(self.adapter, "user_claude", None)
        env = user.environment() if user is not None else {}
        try:
            # Same rule as the startup checks: the `claude` the user's Terminal finds (an explicitly chosen
            # connection profile uses its own command).
            profile = getattr(self.adapter, "profile", None)
            if user is not None and getattr(profile, "profile_id", "terminal") == "terminal":
                cli = user.cli_path()
            else:
                cli = self.adapter.cli() if hasattr(self.adapter, "cli") else None
            claude = cli is not None and Path(cli).is_file() and os.access(cli, os.X_OK) and tool_health.runs(cli, env)
            if cli is None and not hasattr(self.adapter, "cli"):
                claude = True   # no CLI adapter at all (tests, other runtimes): nothing to check
        except (OSError, TypeError):
            claude = False
        found = codex.find(env)
        return {"claude": bool(claude), "codex": found is not None and tool_health.runs(found, env)}

    def task_tool(self) -> str:
        """The tool for a new task session: the one chosen in Settings, falling back to Claude Code if Codex is gone."""
        with self.store.transaction() as connection:
            row = connection.execute("SELECT value_json FROM settings WHERE key='task_tool'").fetchone()
        chosen = json.loads(row[0]) if row else "claude"
        return "codex" if chosen == "codex" and self.tools_available()["codex"] else "claude"

    def tool_chosen(self) -> bool:
        with self.store.transaction() as connection:
            return connection.execute("SELECT 1 FROM settings WHERE key='task_tool'").fetchone() is not None

    def recent_tool(self) -> str | None:
        """Which of the two the user has used more recently on this computer (newest local session), to preselect."""
        user = getattr(self.adapter, "user_claude", None)
        env = user.environment() if user is not None else {}
        home = Path(env.get("HOME") or Path.home())

        def newest(pattern_root: Path, pattern: str) -> float:
            try:
                return max((entry.stat().st_mtime for entry in pattern_root.glob(pattern)), default=0.0)
            except OSError:
                return 0.0
        claude_dir = user.config_dir() if user is not None else home / ".claude"
        claude = newest(claude_dir / "projects", "*/*.jsonl")
        codex_home = Path(env.get("CODEX_HOME") or home / ".codex")
        days = sorted((codex_home / "sessions").glob("*/*/*"))[-3:]    # only the latest days: sessions are many
        codex = max((newest(day, "rollout-*.jsonl") for day in days), default=0.0)
        if not claude and not codex:
            return None
        return "codex" if codex > claude else "claude"

    def set_task_tool(self, actor, tool: str) -> str:
        """Switch the secretary and new tasks to another tool. Only while the secretary is idle, so nothing it is doing
        gets cut off; the tool must start (installed, recent enough, and for Codex Attention's hooks trusted, or the
        user still has to sign in, which they do in the secretary's tab). Then the secretary moves over at once."""
        from attention.i18n import tr
        if actor.kind != "user":
            raise PermissionError("Only the user chooses the tool for new tasks")
        if tool not in ("claude", "codex"):
            raise ValueError("Unknown tool")
        if tool == "codex" and not self.tools_available()["codex"]:
            raise ValueError(tr("没检测到 Codex：在你的终端里找不到 codex 命令。"))
        if tool != self._secretary_tool() and self.secretary_busy():
            raise SecretaryBusy(tr("秘书还在忙，为了不打断它手上的事，等它空闲了再换。"))
        if tool != self._secretary_tool():
            check = getattr(self.preflight, "check_tool", None)
            report = check(tool) if check is not None else {"ok": True}
            if not report["ok"]:
                raise ValueError(" ".join(part for part in (report.get("summary"), report.get("fix")) if part))
            if tool == "codex" and not self._codex_hooks_ready() and not getattr(self, "_codex_hooks_after_login", False):
                raise ValueError(" ".join(part for part in ((self.setup or {}).get("summary"), (self.setup or {}).get("fix"))
                                          if part) or tr("Codex 没能启动。在终端运行 `codex` 看看报什么错。"))
            if self.secretary_busy():   # it picked something up while the check ran
                raise SecretaryBusy(tr("秘书还在忙，为了不打断它手上的事，等它空闲了再换。"))
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO settings(key,value_json) VALUES ('task_tool',?) "
                               "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json", (encode(tool),))
        if tool != self._secretary_tool():
            self._switch_secretary_now()
        return tool

    def _switch_secretary_now(self):
        """The secretary is idle: close it now; the next tick opens it on the new tool (a new session there)."""
        from attention.agents.terminals import SECRETARY
        self._restart_pending = False
        terminal = self.terminals.get(SECRETARY) if getattr(self, "terminals", None) is not None else None
        if terminal is not None and terminal.alive():
            terminal.opened_at = 0.0   # a deliberate restart, not a failed start
            try:
                terminal.process.terminate()
            except OSError:
                pass
        if getattr(self, "terminals", None) is not None:
            self.terminals.last_secretary_start = 0.0

    TOOL_NAMES = {"claude": "Claude Code", "codex": "Codex"}

    def _require_tool(self, session):
        """A task's session can only continue in the tool it was started with; say so plainly when that tool is gone."""
        tool = session.get("tool") if session.get("tool") in self.TOOL_NAMES else "claude"
        if session["capabilities"].get("user_session") or self.tools_available()[tool]:
            return
        other = "codex" if tool == "claude" else "claude"
        raise ToolUnavailable(tool, other, self.tools_available()[other])

    def stranded_tasks(self) -> dict:
        """Open tasks whose session's tool can't be used now, per tool (for Settings' batch move)."""
        available, counts = self.tools_available(), {"claude": 0, "codex": 0}
        with self.store.transaction() as connection:
            rows = connection.execute("SELECT DISTINCT item_id FROM executions WHERE mode='managed' AND state NOT IN ('stopped','accepted')").fetchall()
        for (item_id,) in rows:
            try:
                session = self._task_session(item_id)
                item = self.ledger.item(item_id)
            except ValueError:
                continue
            if session is None or item.get("archived") or item["stage"] in {"completed", "cancelled"}:
                continue
            tool = session.get("tool") if session.get("tool") in counts else "claude"
            if not available[tool]:
                counts[tool] += 1
        return counts

    async def move_stranded(self, actor, tool):
        """Settings' "一起改用": every open task whose tool can't be used now continues in `tool`, with its progress."""
        moved = []
        available = self.tools_available()
        with self.store.transaction() as connection:
            rows = connection.execute("SELECT DISTINCT item_id FROM executions WHERE mode='managed' AND state NOT IN ('stopped','accepted')").fetchall()
        for (item_id,) in rows:
            session = self._task_session(item_id)
            if session is None or available.get(session.get("tool") or "claude", True):
                continue
            item = self.ledger.item(item_id)
            if item.get("archived") or item["stage"] in {"completed", "cancelled"}:
                continue
            await self.switch_task_tool(actor, item_id, tool)
            moved.append(item_id)
        return {"moved": moved}

    def _transcript_excerpt(self, session, limit=12) -> str:
        """The last few exchanges from the session's own record on this computer. It survives the tool being
        uninstalled, so a task moved to the other tool can pick up the conversation, not only Attention's notes."""
        from attention.agents import codex
        session_id = session["locator"].get("session_id")
        if not session_id:
            return ""
        user = getattr(self.adapter, "user_claude", None)
        env = user.environment() if user is not None else {}
        try:
            path = codex.session_file(env, session_id) if session["tool"] == "codex" else (user.session_file(session_id) if user else None)
        except (OSError, ValueError):
            path = None
        if path is None or not Path(path).is_file():
            return ""
        turns = []
        try:
            with open(path, encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if session["tool"] == "codex":
                        payload = entry.get("payload") or {}
                        if entry.get("type") != "response_item" or payload.get("type") != "message" or payload.get("role") not in ("user", "assistant"):
                            continue
                        role, parts = payload["role"], payload.get("content") or []
                    else:
                        if entry.get("type") not in ("user", "assistant"):
                            continue
                        role, parts = entry["type"], (entry.get("message") or {}).get("content") or []
                    if isinstance(parts, str):
                        parts = [{"type": "text", "text": parts}]
                    text = " ".join(str(part.get("text", "")) for part in parts if isinstance(part, dict) and part.get("type") in ("text", "input_text", "output_text"))
                    text = " ".join(text.split())
                    if text and not text.startswith("<"):   # skip injected environment/context blocks
                        turns.append(("用户" if role == "user" else "助手") + "：" + text[:400])
        except OSError:
            return ""
        return "\n".join(turns[-limit:])[:4000]

    async def switch_task_tool(self, actor, item_id, tool):
        """The user's "改用 Codex / Claude Code 继续": a new session in the other tool, starting from the old one's
        progress (Attention's notes plus the recent conversation on this computer). The old one is no longer the task's."""
        if actor.kind != "user":
            raise PermissionError("Only the user moves a task to another tool")
        if tool not in self.TOOL_NAMES:
            raise ValueError("Unknown tool")
        if not self.tools_available()[tool]:
            raise ValueError(f"{self.TOOL_NAMES[tool]} isn't available in your Terminal")
        item = self.ledger.item(item_id)
        session = self._task_session(item_id, include_stopped=True)
        if session is not None and session["tool"] == tool and session["state"] != "stopped":
            raise ValueError(f"This task already uses {self.TOOL_NAMES[tool]}")
        carried = ""
        if session is not None:
            reports = [report.get("summary", "") for report in self.executions.reports(session["execution_id"], limit=3)]
            notes = "\n".join(text for text in [session.get("summary") or "", *reports] if text)[:3000]
            talk = self._transcript_excerpt(session)
            old = self.TOOL_NAMES.get(session["tool"], session["tool"])
            parts = [f"这个任务之前是用 {old} 做的，现在改用 {self.TOOL_NAMES[tool]} 继续。"]
            if notes:
                parts.append("此前的进展：\n" + notes)
            if talk:
                parts.append("之前对话的最后几轮：\n" + talk)
            waiting = missed(TaskMessages(self.store).waiting(session["execution_id"]))
            if waiting:
                parts.append(waiting)
            carried = "\n\n".join(parts)
            self._retire_sessions(item_id, actor)
        objective = (item.get("next_action") or item["title"]) + ("\n\n" + carried if carried else "")
        execution = self.executions.create(item_id, objective, "推进这件事；关键进展、阻塞和结果用 report_progress 告诉秘书。", actor, tool=tool)
        execution.pop("created", None)
        await self._launch_execution(execution, objective, fresh=True, user_initiated=True)
        return {"terminal": execution["execution_id"], "created": True, "tool": tool}

    async def open_task_session(self, actor, item_id):
        """The user's "去推进": open the task's one session, creating it on first use."""
        if actor.kind != "user":
            raise PermissionError("Only the user opens a task session this way")
        item = self.ledger.item(item_id)
        session, carried = self._current_session(item_id, actor)
        if session is not None and session["state"] == "queued":
            return {"terminal": await self.initiatives.take_over(item_id), "created": True}   # skips the secretary's queue
        if session is not None:
            self._require_tool(session)
            await self.reopen_execution_terminal(actor, session["execution_id"])
            return {"terminal": session["execution_id"], "created": False}
        stopped = None if carried else self._task_session(item_id, include_stopped=True)
        if stopped is not None and stopped["state"] == "stopped" and stopped["mode"] == "managed":
            await self.resume_execution(stopped["execution_id"], actor)   # the user continues the session they stopped
            return {"terminal": stopped["execution_id"], "created": False}
        objective = (item.get("next_action") or item["title"]) + ("\n\n" + carried if carried else "")
        execution = self.executions.create(item_id, objective, "推进这件事；关键进展、阻塞和结果用 report_progress 告诉秘书。", actor,
                                           tool=self.task_tool())
        execution.pop("created", None)
        if execution["state"] == "stopped":
            await self.resume_execution(execution["execution_id"], actor)
        else:
            await self._launch_execution(execution, objective, fresh=True, user_initiated=True)
        return {"terminal": execution["execution_id"], "created": True}

    async def _move_task_to_tool(self, context, item_id: str, tool: Literal["claude", "codex"], source_refs: list[str]):
        """Continue a task in the other tool (Claude Code or Codex) because the user asked you to, for example when its
        tool is no longer available. A new session starts there with the task's progress; the old one is retired.
        Cite the user's own message agreeing to it in source_refs."""
        self.ledger._require_user_word(source_refs, "move a task to another tool")
        return await self.switch_task_tool(ActorContext(kind="user", actor_id="secretary-on-user-word"), item_id, tool)

    def _close_execution(self, context, execution_id: str):
        """Close an execution's terminal when its work is done. Its session is kept: it can be reopened any time.
        If the user is typing there, closing waits until they stop."""
        execution = self.executions.get(execution_id)
        if execution["mode"] != "managed":
            raise ValueError("Only managed executions have a terminal to close")
        if execution["capabilities"].get("initiative") and (execution["state"] == "queued" or not execution["capabilities"].get("delivered")):
            self.initiatives.decline(execution["item_id"])   # dropping your own research before it delivered: not again
            return {"closing": True, "declined": True}
        self.terminals.request_close(execution_id)
        return {"closing": True, "session_id": execution["locator"].get("session_id")}

    def _offer_first_step(self, context, item_id: str):
        """Record that you offered the user to do this item's first step (call it right after asking). If they say
        yes, create_execution with requested_by. If they don't answer within 24 hours (talking about other things
        counts as no answer), you may start research on your own: create_execution without requested_by, research
        only. Offering again keeps the first time."""
        result = self.initiatives.offer(item_id)
        events_of(self).record("offer", item=item_id)
        return result

    def _decline_first_step(self, context, item_id: str, said_by: str):
        """The user said they don't want the first step you offered ("不用", "先别做"). said_by: the ID of their message.
        Nothing starts on its own for this item afterwards; only their own request does."""
        self.ledger._require_user_word([said_by], "decline this")
        self.initiatives.claim(item_id, "declined")
        events_of(self).record("offer_declined", item=item_id)
        return {"declined": True}

    def _link_session(self, context, item_id: str, session_id: str):
        """After the user confirms the todo you prepared from their own Claude session, attach that session to it.
        The Host checks the session exists locally; the user can then reopen it from the todo."""
        import re as _re
        if not _re.fullmatch(r"[0-9a-fA-F-]{8,64}", session_id or ""):
            raise ValueError("Not a Claude session ID")
        matches = list((self.terminals.claude_dir() / "projects").glob(f"*/{session_id}.jsonl"))
        if len(matches) != 1:
            raise ValueError("No local Claude session with this ID was found")
        workspace = None
        with matches[0].open(encoding="utf-8", errors="replace") as stream:
            for number, line in enumerate(stream):
                if number > 5000:
                    break
                try:
                    cwd = json.loads(line).get("cwd")
                except ValueError:
                    continue
                if isinstance(cwd, str) and Path(cwd).is_dir():
                    workspace = cwd
                    break
        if workspace is None:
            raise ValueError("The session's working directory could not be determined")
        execution = self.executions.link_user_session(item_id, session_id, workspace, self._actor(context))
        self._retire_sessions(item_id, self._actor(context), keep=execution["execution_id"])  # one session per task
        # The user confirmed taking over this session: its folder becomes the task's project folder.
        if not self.ledger.item(item_id).get("project_dir"):
            self.ledger.attach_project_dir(item_id, workspace, self._actor(context))
        return {"execution_id": execution["execution_id"], "session_id": session_id, "workspace": workspace}

    async def reopen_execution_terminal(self, actor, execution_id):
        """The user reopens a task's execution terminal on the same session."""
        if actor.kind != "user":
            raise PermissionError("Only the user reopens an execution terminal")
        execution = self.executions.get(execution_id)
        if execution["capabilities"].get("user_session"):
            self._open_user_session(execution, actor)
            return {"open": True}
        if execution["mode"] != "managed" or execution["state"] == "stopped":
            raise ValueError("This execution cannot be reopened")
        if self.terminals.get(execution_id):
            return {"open": True}
        await self._launch_execution(execution, None, user_initiated=True)
        return {"open": True}

    async def resume_execution(self, execution_id, actor):
        """Only an explicit user action can revive the same stopped managed execution."""
        if actor.kind != "user":
            raise PermissionError("Only the user may continue a stopped execution")
        execution = self.executions.get(execution_id)
        item = self.ledger.item(execution["item_id"])
        if (execution["mode"] != "managed" or execution["state"] != "stopped"
                or item["archived"] or item["stage"] in {"completed", "cancelled"} or item.get("capture_only")):
            raise PermissionError("This execution cannot be continued")
        with self.store.transaction() as connection:
            active = connection.execute("SELECT 1 FROM quota_reservations q JOIN runs r ON q.run_id=r.run_id WHERE r.goal_id=? AND q.released_at IS NULL", (execution["goal_id"],)).fetchone()
            if active:
                raise PermissionError("Previous execution is not confirmed stopped")
            goal = connection.execute("SELECT fence,state FROM goal_contracts WHERE goal_id=?", (execution["goal_id"],)).fetchone()
            grant = connection.execute("SELECT grant_id FROM task_grants WHERE goal_id=? ORDER BY rowid DESC LIMIT 1", (execution["goal_id"],)).fetchone()
            if not goal or goal["state"] != "paused" or not grant:
                raise PermissionError("Stopped execution needs its existing scoped authorization")
            connection.execute("UPDATE goal_contracts SET state='active' WHERE goal_id=?", (execution["goal_id"],))
            connection.execute("UPDATE task_grants SET revoked_at=NULL,fence=?,issued_by=?,issued_at=? WHERE grant_id=?",
                               (goal["fence"], actor.actor_id, self.clock.now().isoformat(), grant[0]))
            connection.execute("UPDATE executions SET state='idle' WHERE execution_id=?", (execution_id,))
            source = self.store.ingest(RuntimeEvent(event_id=str(uuid4()), source="user",source_key="resume:"+str(uuid4()),
                                      kind="user.execution.continue",goal_id="__office__",payload={"execution_id":execution_id},created_at=self.clock.now()), actor)
            self.ledger._write(connection,item["id"],item["collection"],self.ledger.record(item["id"])["data"],actor,[source],kind="execution.continued")
        try:
            await self._launch_execution(self.executions.get(execution_id), CONTINUE_STOPPED,user_initiated=True)
        except Exception:
            if execution["goal_id"]:
                await self.supervisor.pause_goal(execution["goal_id"])
            self.executions.revoke(execution_id, actor)
            raise
        return {"continued": True, "execution_id": execution_id}

    async def _continue_execution(self, context, execution_id: str, purpose: str, requested_by: str | None = None):
        """Continue the same registered execution after a result or a bounded follow-up question.
        For research you started on your own initiative, cite the user's message as requested_by once it has delivered."""
        execution = self.executions.get(execution_id)
        if execution["mode"] != "managed" or execution["state"] in {"stopped", "queued"}:
            raise PermissionError("Execution cannot be automatically resumed")
        if requested_by is not None:
            self.ledger._require_user_word([requested_by], "ask for more work")
        else:
            self.initiatives.allow_follow_up(execution)
        return {"run_id": await self._launch_execution(execution, purpose), "execution_id": execution_id}

    async def _start_executor(self, execution, request, purpose, user_initiated=False, folder=None):
        """In terminal mode an executor gets its own tab; the handoff is typed in as its first message."""
        with self.store.transaction() as connection:
            goal = connection.execute("SELECT fence FROM goal_contracts WHERE goal_id=?", (request.goal_id,)).fetchone()
        if goal:
            request = request.model_copy(update={"fence": goal[0]})
        if not self.terminals.available():
            return await self.supervisor.start(request)
        ident = execution["execution_id"]
        existing = self.terminals.get(ident)
        messages, message = TaskMessages(self.store), None
        # Handed over before Attention last stopped and never typed in: the reopened session gets them now.
        waiting = [] if existing else messages.waiting(ident)
        saved = []
        if purpose is not None and purpose != CONTINUE_STOPPED:   # (that one is said again by the next 去推进)
            saved = [messages.save(ident, purpose)]
        if waiting:
            objective = execution["handoff"].get("objective", "")
            purpose = "\n\n".join(text for text in [purpose, missed(waiting, known=objective)] if text) or objective
        if purpose is not None:
            # One short line on screen; the full handoff reaches Claude as hidden context (same as the secretary's own).
            from attention.i18n import tr
            title = (execution["handoff"].get("title") or execution["handoff"]["objective"])[:30]
            line = "📋 " + (tr("推进：") if user_initiated else tr("秘书：")) + title
            message = TaskMessage.of(line, EXECUTOR_NOTE + "\n" + _handoff_text(execution, purpose, folder),
                                     [entry["id"] for entry in waiting] + saved)
        if existing:
            if message:
                existing.queue.append(message)
            return existing.run_id
        self.terminals.forget(ident)
        try:
            terminal = self.terminals.open(ident, execution["handoff"].get("title") or execution["handoff"]["objective"][:40],
                                           request, message, user_initiated=user_initiated)
        except Exception:
            messages.arrived(saved)   # whoever asked is told it didn't start; it isn't waiting for anything
            raise
        return terminal.run_id

    @staticmethod
    def _renew_actions(connection, ident):
        """A task keeps its grant from when it was created; tools added since are part of every task session."""
        row = connection.execute("SELECT scope_json FROM task_grants WHERE grant_id=? AND revoked_at IS NULL", (ident,)).fetchone()
        scope = json.loads(row[0]) if row else {}
        if row and not EXECUTION_ACTIONS <= set(scope.get("actions", [])):
            scope["actions"] = sorted(EXECUTION_ACTIONS | set(scope.get("actions", [])))
            connection.execute("UPDATE task_grants SET scope_json=? WHERE grant_id=?", (encode(scope), ident))

    async def _launch_execution(self, execution, purpose, fresh=False, user_initiated=False):
        ident = execution["execution_id"]
        project_dir = self.ledger.item(execution["item_id"]).get("project_dir")
        if project_dir and Path(project_dir).is_dir():
            return await self._launch_project_execution(execution, Path(project_dir), purpose, fresh, user_initiated)
        workspace = self.artifacts.paths.workspace_root() / "executions" / ident
        workspace.mkdir(parents=True, exist_ok=True, mode=0o700)
        contract = GoalContract(
            goal_id=ident, task_id=execution["item_id"], task_kind="research",
            objective=execution["handoff"]["objective"],
            criteria=[{"id": "expected_outcome", "kind": "user_interaction",
                       "description": execution["handoff"]["expected_outcome"]}],
            read_roots=[workspace], write_roots=[workspace],
        )
        scope = {"actions": sorted(EXECUTION_ACTIONS), "read_roots": [str(workspace)],
                 "write_roots": [str(workspace)], "source_hosts": []}
        with self.store.transaction() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO task_pools VALUES (?,?,?,?,'active')",
                (ident, encode(scope), "secretary-role", self.clock.now().isoformat()),
            )
            connection.execute(
                "INSERT OR IGNORE INTO goal_contracts(goal_id,task_id,contract_json,state,fence,created_at) "
                "VALUES (?,?,?,'active',1,?)",
                (ident, execution["item_id"], contract.model_dump_json(), self.clock.now().isoformat()),
            )
            connection.execute(
                "INSERT OR IGNORE INTO task_grants(grant_id,goal_id,pool_id,fence,scope_json,issued_by,issued_at) "
                "VALUES (?,?,?,1,?,?,?)",
                (ident, ident, ident, encode(scope), "secretary-role", self.clock.now().isoformat()),
            )
            self._renew_actions(connection, ident)
            previous = connection.execute(
                "SELECT session_id FROM runs WHERE goal_id=? AND role='worker' AND session_id IS NOT NULL "
                "ORDER BY rowid DESC LIMIT 1", (ident,),
            ).fetchone()
            connection.execute(
                "UPDATE executions SET goal_id=?,worker_id=?,locator_json=?,updated_at=? WHERE execution_id=?",
                (ident, ident, encode({"workspace": str(workspace), **(
                    {"session_id": previous[0]} if previous else {}
                )}), self.clock.now().isoformat(), ident),
            )
        # Agents without a project share one working folder: Claude asks to trust each new folder, so the user
        # confirms once instead of for every execution. Each execution keeps its files in its own subfolder.
        request = RunRequest(
            run_id=str(uuid4()), goal_id=ident, role="worker", worker_id=ident,
            cwd=self.artifacts.paths.workspace_root(), write_root=workspace, grant_id=ident, fence=1, input_event_ids=[],
            purpose=encode({"handoff": execution["handoff"], "request": purpose,
                            "execution_id": ident, "reporting": "Use report_progress for key changes and final results."}),
            profile_id=getattr(getattr(self.adapter, "profile", None), "profile_id", "current"),
            tool=execution["tool"] if execution["tool"] in ("claude", "codex") else "claude",
            session_id=None if fresh or not previous else previous[0],
        )
        run_id = await self._start_executor(execution, request, purpose, user_initiated, folder=workspace)
        with self.store.transaction() as connection:
            connection.execute("UPDATE executions SET state='running' WHERE execution_id=?", (ident,))
        return run_id

    async def _launch_project_execution(self, execution, project: Path, purpose, fresh=False, user_initiated=False):
        """An executor for a task with a project folder starts right there, the way the user's own `claude` would, so
        it follows the project's CLAUDE.md, Skills and MCP. The user usually takes it over; the secretary only tracks."""
        ident = execution["execution_id"]
        contract = GoalContract(
            goal_id=ident, task_id=execution["item_id"], task_kind="research",
            objective=execution["handoff"]["objective"],
            criteria=[{"id": "expected_outcome", "kind": "user_interaction",
                       "description": execution["handoff"]["expected_outcome"]}],
            read_roots=[project], write_roots=[project],
        )
        scope = {"actions": sorted(EXECUTION_ACTIONS), "read_roots": [str(project)], "write_roots": [str(project)], "source_hosts": []}
        with self.store.transaction() as connection:
            connection.execute("INSERT OR IGNORE INTO task_pools VALUES (?,?,?,?,'active')",
                               (ident, encode(scope), "secretary-role", self.clock.now().isoformat()))
            connection.execute("INSERT OR IGNORE INTO goal_contracts(goal_id,task_id,contract_json,state,fence,created_at) "
                               "VALUES (?,?,?,'active',1,?)", (ident, execution["item_id"], contract.model_dump_json(), self.clock.now().isoformat()))
            connection.execute("INSERT OR IGNORE INTO task_grants(grant_id,goal_id,pool_id,fence,scope_json,issued_by,issued_at) "
                               "VALUES (?,?,?,1,?,?,?)", (ident, ident, ident, encode(scope), "secretary-role", self.clock.now().isoformat()))
            self._renew_actions(connection, ident)
            previous = connection.execute("SELECT session_id FROM runs WHERE goal_id=? AND role='worker' AND session_id IS NOT NULL "
                                          "ORDER BY rowid DESC LIMIT 1", (ident,)).fetchone()
            connection.execute("UPDATE executions SET goal_id=?,worker_id=?,locator_json=?,updated_at=? WHERE execution_id=?",
                               (ident, ident, encode({"workspace": str(project), "project": True,
                                                      **({"session_id": previous[0]} if previous else {})}),
                                self.clock.now().isoformat(), ident))
        request = RunRequest(
            run_id=str(uuid4()), goal_id=ident, role="worker", worker_id=ident, cwd=project, write_root=project, project=True,
            grant_id=ident, fence=1, input_event_ids=[],
            purpose=encode({"handoff": execution["handoff"], "request": purpose, "execution_id": ident}),
            profile_id=getattr(getattr(self.adapter, "profile", None), "profile_id", "current"),
            tool=execution["tool"] if execution["tool"] in ("claude", "codex") else "claude",
            session_id=None if fresh or not previous else previous[0],
        )
        run_id = await self._start_executor(execution, request, purpose, user_initiated)
        with self.store.transaction() as connection:
            connection.execute("UPDATE executions SET state='running' WHERE execution_id=?", (ident,))
        return run_id

    def _get_execution(self, context, execution_id: str | None = None):
        """Read the execution handoff, known location and scoped progress reports."""
        ident = execution_id or context.goal_id
        if context.role == "worker" and ident != context.goal_id:
            raise PermissionError("Execution belongs to another worker")
        return {"execution": self.executions.get(ident), "reports": self.executions.reports(ident, limit=20),
                "progress_requests":self.progress_requests.list(ident)}

    def _list_executions(self, context, item_id: str | None = None,
                         limit: Annotated[int, Field(ge=1,le=200,strict=True)] = 100,
                         offset: Annotated[int, Field(ge=0,strict=True)] = 0,
                         snapshot: str | None = None):
        """Locate executions in revision-bound pages without importing full transcripts."""
        return self.executions.page(item_id,limit,offset,snapshot)

    def _read_execution_artifact(self, context, execution_id: str, artifact_id: str,
                                 offset: Annotated[int, Field(ge=0, strict=True)] = 0,
                                 limit: Annotated[int, Field(ge=1, le=8000, strict=True)] = 6000):
        """Read a specific registered executor's delivered artifact when a detail is needed, not its raw files or chat."""
        if self.policy.check(context, "read_execution_artifact", {}).verdict != "allow":
            raise PermissionError("Only the active secretary may read a delivered execution artifact")
        execution = self.executions.get(execution_id)
        if not execution["goal_id"]:
            raise ValueError("This external artifact remains at its reported external location")
        artifact = self.artifacts.get(artifact_id, SimpleNamespace(goal_id=execution["goal_id"]))
        text = artifact.path.read_text(encoding="utf-8")
        if offset > len(text):
            raise ValueError("Artifact offset exceeds content")
        end = min(len(text), offset + limit)
        return {"artifact_id": artifact_id, "execution_id": execution_id, "body": text[offset:end],
                "total_chars": len(text), "next_offset": end if end < len(text) else None,
                "sha256": artifact.sha256, "untrusted": True}

    def _report_progress(self, context,
                         kind: Literal["started", "milestone", "direction_changed", "blocked", "decision_needed", "result_ready", "turn_completed", "stopped"],
                         summary: str, event_key: str,
                         evidence: list[str] | None = None, next_action: str = ""):
        """Report a milestone, changed direction, blocker or result; this does not authorize any action."""
        execution = self.executions.get(context.goal_id)
        if context.role != "worker" or execution["worker_id"] != context.actor_id:
            raise PermissionError("Only the bound execution may report progress")
        key = context.run_id + ":" + event_key
        with self.store.transaction() as connection:
            previous = connection.execute(
                "SELECT body_json FROM execution_reports WHERE execution_id=? AND event_key=?",
                (context.goal_id, key),
            ).fetchone()
        prior = json.loads(previous[0]) if previous else {}
        received = self.executions.receive(context.goal_id, {
            "event_key": key, "sequence": prior.get("sequence", execution["last_sequence"] + 1),
            "kind": kind, "summary": summary, "next_action": next_action,
            "evidence": evidence or [], "occurred_at": prior.get("occurred_at", self.clock.now().isoformat()),
        })
        if kind == "result_ready":
            self.initiatives.on_result(self.executions.get(context.goal_id))
        from attention.goals.executions import NEWS
        if kind in NEWS and not received.get("duplicate"):
            received["memory"] = ("If the user decided something or you found out something that will still matter, "
                                  "bring the task's memory file up to date too (read_memory, write_memory).")
        return received

    def _publish_home(self, context, today: list[dict], conclusions: list[dict]):
        """Publish the secretary's home summary. Include item_id and text in each entry."""
        for entries in (today, conclusions):
            if len(entries) > 30:
                raise ValueError("Home summary has too many entries")
            for entry in entries:
                if entries is today and "text" not in entry:
                    entry["text"] = ""   # today's list shows the item's own title and next step
                if set(entry) - {"item_id", "text"} or not isinstance(entry.get("text"), str) or len(entry["text"]) > 4000 \
                        or (entries is not today and not entry["text"]):
                    raise ValueError("Home entries require bounded text")
                if entries is today and len(entry["text"].strip()) > 50:
                    raise ValueError("Each of today's items must be one line of at most 50 characters saying what to do; "
                                     "drop caveats and context and rewrite: " + entry["text"][:60])
                if entries is today:
                    # Everything on today's list comes from the user's items, so each entry can be marked done.
                    if not entry.get("item_id"):
                        raise ValueError("Each of today's items must have the item_id of an open item from the user's items; "
                                         "create the item first if it isn't one yet: " + entry["text"][:60])
                    item = self.ledger.item(entry["item_id"])
                    if item.get("archived") or item["stage"] in {"completed", "cancelled"}:
                        raise ValueError("Today's items must be open items; this one is " + item["stage"] + ": " + item["title"][:60])
                    entry["text"] = entry["text"] or item["title"]
                elif entry.get("item_id"):
                    self.ledger.item(entry["item_id"])
        with self.store.transaction() as connection:
            cursor = connection.execute("SELECT COALESCE(MAX(rowid),0) FROM inbox_events").fetchone()[0]
            connection.execute(
                "INSERT INTO secretary_projections VALUES ('home',?,?,1,?) "
                "ON CONFLICT(name) DO UPDATE SET body_json=excluded.body_json,basis_cursor=excluded.basis_cursor,"
                "version=secretary_projections.version+1,updated_at=excluded.updated_at",
                (encode({"today": today, "conclusions": conclusions}), cursor, self.clock.now().isoformat()),
            )
        return {"published": True}

    def _item_decision(self, context, question: str, proposal: dict, item_id: str | None = None):
        """Ask only for a material choice; waiting on it does not stop other work."""
        if item_id:
            self.ledger.item(item_id)
        if context.role == "worker":
            item_id = self.executions.get(context.goal_id)["item_id"]
        ident = self.decisions.create(context.goal_id, question, proposal)
        DeliveryService(self.store).enqueue(context.goal_id, {"kind": "decision", "text": question, "decision_id": ident}, "decision:" + ident)
        checkpoint = self.checkpoints.load(context.goal_id) or {}
        self.checkpoints.save(context.goal_id, context.fence, {**checkpoint, "waiting_decision": ident})
        result = {"decision_id": ident, "status": "waiting_user", "next": "save progress and end this run"}
        with self.store.transaction() as connection:
            connection.execute(
                # A repeated identical question reuses its pending decision; record it once.
                "INSERT OR IGNORE INTO secretary_decisions(decision_id,item_id,action) VALUES (?,?,?)",
                (result["decision_id"], item_id, "clarification"),
            )
        return result

    def _asking_execution(self, goal_id):
        with self.store.transaction() as connection:
            row = connection.execute("SELECT execution_id FROM executions WHERE goal_id=?", (goal_id,)).fetchone()
        return row[0] if row else None

    def _close_question(self, context, decision_id: str, answer: str, source_refs: list[str]):
        """The user answered a pending question in their own words: close its card. `answer` is what they decided, in
        one line; cite their message. Not for delete confirmations. When the result has asked_by_execution, an
        executor asked: pass the answer on to it with continue_execution."""
        from attention.goals.decisions import close_answered
        asked_by = self._asking_execution(close_answered(self.store, decision_id, answer, source_refs)["goal_id"])
        return {"closed": decision_id, **({"asked_by_execution": asked_by} if asked_by else {})}

    async def _deliver_to_terminal(self, actionable):
        from attention.agents.terminals import SECRETARY
        if not self.terminals.can_inject(SECRETARY):
            return {"started": [], "waiting": "secretary_busy"}
        # The routine check gets a turn of its own: batched with what the user just did, its "nothing to report" reply
        # would swallow that (the user saw no sign of marking an item done).
        own = [event for event in actionable if not self._is_periodic(event)]
        handoffs = [event for event in own if event.kind == "secretary.handoff"]
        batch = handoffs[:1] or (own or actionable)[:25]
        ids = [event.event_id for event in batch]
        terminal = self.terminals.get(SECRETARY)
        facts=None
        if any(self._is_periodic(event) for event in batch):
            from attention.inspection import InspectionSnapshot
            with self.store.transaction() as db:
                row=db.execute("SELECT value_json FROM settings WHERE key='inspection_completed_cursor'").fetchone()
            facts=InspectionSnapshot(self).build(since_cursor=json.loads(row[0]) if row else 0)
        terminal.delivery_id = self.terminals.deliveries.prepare(terminal, ids,inspection_cursor=facts['cursor'] if facts else None)
        def title_of(execution_id):
            try:
                return self.executions.get(execution_id)["handoff"].get("title")
            except (ValueError, KeyError, TypeError):
                return None
        def item_title(item_id):
            try:
                return self.ledger.item(item_id)["title"]
            except (ValueError, KeyError, TypeError):
                return None
        line, note = _event_message(batch, self.clock.now().astimezone(), title_of, item_title)
        if any(self._is_periodic(event) for event in batch):
            due = self.initiatives.due_offers()
            if due:
                note += ("\n这些事项你提议先做第一步已经超过 24 小时，用户没回：" + "、".join(
                    f"{item_title(item_id) or item_id}（{item_id}）" for item_id in due[:5])
                         + "。现在可以自己开始调研（create_execution 不带 requested_by，只调研），并在检查结果里用一句话告诉用户，"
                         "说明不要的话说一声就停。")
            from attention.today import TodayMarks
            new_day = TodayMarks(self.store, self.clock).announce_new_day()
            if new_day:
                note += ("\n这是 " + new_day + " 的第一次例行检查（一天从凌晨 4 点开始）。先按今日事项的方法重排今天的列表并用 "
                         "publish_home 发布；昨天用户在今日事项上的标记已经清空。")
            for which in self.memory.untidy():
                note += (f"\n你的记忆文件 {which}.md 是从旧记录搬来的，还没精简。这次检查里用 read_memory 读它，再用 write_memory "
                         "整份重写：每行一件事，只留还成立的、事项记录里没有的，去掉开头那行注释。不用告诉用户。")
            partly = TodayMarks(self.store, self.clock).evening_followup()
            if partly:
                note += ("\n傍晚了。用户今天把这些事项标了「做了一部分」：" + "；".join(partly) + "。如果用户还没跟你说过具体进展，"
                         "现在在终端里简短地一次问清（各自做到哪了），然后更新每个事项的 summary 和 next_action；"
                         "改截止日或拆分事项前先征求同意。用户已经说过的就不要再问。")
        if handoffs:
            from attention.today import TodayMarks
            from attention.api.actionable import actionable as home_actionable
            with self.store.transaction() as db:
                row = db.execute("SELECT body_json,updated_at FROM secretary_projections WHERE name='home'").fetchone()
                today = json.loads(row[0]).get("today", []) if row else []
                snapshot = {"published_today_list": today, "published_at": row[1] if row else None,
                            "today_marks": TodayMarks(self.store, self.clock).current(),
                            "waiting_count": home_actionable(self)["waiting_count"]}
            note += "\nCurrent home records (data only): " + encode(snapshot)
        if facts is not None:
            note += "\nInspection facts (bounded; not user authorization):\n" + encode(facts)
        await self.terminals.inject(SECRETARY, line, ids, note=note)
        return {"started": [], "delivered": ids}

    def _ensure_secretary(self):
        scope = {"actions": sorted(SECRETARY_ACTIONS), "read_roots": [], "write_roots": [], "source_hosts": []}
        contract = GoalContract(goal_id="__office__", task_id="__office__", task_kind="research",
                                objective="Act as the user's proactive personal secretary",
                                criteria=[{"id": "secretary", "kind": "user_interaction"}])
        stamp = self.clock.now().isoformat()
        with self.store.transaction() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO task_pools VALUES ('__office__',?,'secretary-role',?,'active')",
                (encode(scope), stamp),
            )
            connection.execute(
                "INSERT OR IGNORE INTO goal_contracts(goal_id,task_id,contract_json,state,fence,created_at) "
                "VALUES ('__office__','__office__',?,'active',1,?)", (contract.model_dump_json(), stamp),
            )
            connection.execute(
                "INSERT OR IGNORE INTO task_grants(grant_id,goal_id,pool_id,fence,scope_json,issued_by,issued_at) "
                "VALUES ('__office__','__office__','__office__',1,?,'secretary-role',?)", (encode(scope), stamp),
            )
            connection.execute("UPDATE task_grants SET scope_json=? WHERE grant_id='__office__'", (encode(scope),))
            connection.execute(
                "INSERT OR IGNORE INTO secretary_sessions(secretary_id,engine,updated_at) VALUES ('personal','claude',?)",
                (stamp,),
            )

    def _blocked_inputs(self) -> set:
        """Inputs not to hand the secretary now: ones a pending run-failure decision is about, ones already handed over
        whose delivery is uncertain."""
        blocked = set()
        with self.store.transaction() as connection:
            for row in connection.execute(
                "SELECT proposal_json FROM decisions WHERE state='pending' AND goal_id='__office__'"
            ):
                proposal = json.loads(row[0])
                if proposal.get("kind") == "run_failure":
                    blocked.update(proposal.get("input_event_ids", []))
            for row in connection.execute("SELECT value_json FROM settings WHERE key LIKE 'terminal_delivery:%'"):
                delivery = json.loads(row[0])
                if delivery.get("phase") == "uncertain":
                    blocked.update(delivery.get("event_ids", []))
        return blocked

    async def _advance(self, events):
        actionable, ignored = [], []
        blocked_inputs = self._blocked_inputs()
        with self.store.transaction() as connection:
            main_running = connection.execute(
                "SELECT 1 FROM runs WHERE role='main' AND state IN ('queued','running')"
            ).fetchone() is not None
        periodic = [event for event in events if self._is_periodic(event)]
        # One periodic check at most: skipped while a background secretary run is busy, collapsed after downtime.
        # A resident terminal keeps the main slot but still receives the (latest) check when it is idle.
        terminal_mode = self.terminals.available()
        skip_all = main_running and not terminal_mode
        ignored_periodic = [event.event_id for event in (periodic if skip_all else periodic[:-1])]
        for event in events:
            if event.event_id in blocked_inputs:
                continue
            if event.event_id in ignored_periodic:
                ignored.append(event.event_id)
                continue
            if event.source == "host" and event.kind in {"run.failed", "run.interrupted"}:
                with self.store.transaction() as connection:
                    row = connection.execute(
                        "SELECT execution_id FROM executions WHERE goal_id=?", (event.goal_id,)
                    ).fetchone()
                if row:
                    execution = self.executions.get(row[0])
                    if execution["state"] not in {"stopped", "accepted"}:
                        self.executions.receive(row[0], {
                            "event_key": event.kind + ":" + event.run_id,
                            "sequence": execution["last_sequence"] + 1, "kind": "blocked",
                            "summary": "The owned execution was interrupted or failed before producing a complete result.",
                            "occurred_at": event.created_at.isoformat(),
                        })
                ignored.append(event.event_id)
            elif event.source == "worker" and event.kind == "run.finished":
                with self.store.transaction() as connection:
                    row = connection.execute(
                        "SELECT execution_id FROM executions WHERE goal_id=?", (event.goal_id,)
                    ).fetchone()
                if row:
                    execution = self.executions.get(row[0])
                    if execution["state"] not in {"stopped", "accepted"}:
                        summary = str(event.payload.get("result") or "Execution turn ended without a result summary.")[:12000]
                        self.executions.receive(row[0], {
                            "event_key": "run:" + event.run_id, "sequence": execution["last_sequence"] + 1,
                            "kind": "turn_completed" if event.payload.get("status") == "success" else "blocked",
                            "summary": summary, "occurred_at": event.created_at.isoformat(),
                        })
                    session = event.payload.get("session_id")
                    if session:
                        with self.store.transaction() as connection:
                            locator = {**execution["locator"], "session_id": session}
                            connection.execute(
                                "UPDATE executions SET locator_json=? WHERE execution_id=?", (encode(locator), row[0])
                            )
                ignored.append(event.event_id)
            elif event.source == "host" and event.kind == "secretary.handoff":
                if event.payload.get("tool") != self._secretary_tool():
                    ignored.append(event.event_id)
                elif terminal_mode:
                    actionable.append(event)
            elif event.source == "user" or event.source == "timer" or (
                event.source == "host" and event.kind in SECRETARY_HOST_EVENTS
            ):
                actionable.append(event)
            else:
                if event.source == "agent" and event.kind == "run.finished":
                    self._observe_model(event)
                if event.source == "agent" and event.kind == "run.finished" and event.payload.get("session_id"):
                    with self.store.transaction() as connection:
                        connection.execute(
                            "UPDATE secretary_sessions SET session_id=?,updated_at=? WHERE secretary_id='personal'",
                            (event.payload["session_id"], self.clock.now().isoformat()),
                        )
                ignored.append(event.event_id)
        if ignored:
            self.store.claim(ignored, "secretary-observer")
            self.store.finish_events(ignored, "secretary-observer")
        if not actionable:
            return {"started": []}
        if terminal_mode:
            return await self._deliver_to_terminal(actionable)
        self._ensure_secretary()
        with self.store.transaction() as connection:
            active = connection.execute(
                "SELECT 1 FROM runs WHERE role='main' AND state IN ('queued','running')"
            ).fetchone()
            session = connection.execute("SELECT session_id FROM secretary_sessions WHERE secretary_id='personal'").fetchone()
        if active:
            return {"started": []}
        workspace = self.artifacts.paths.workspace_root()
        workspace.mkdir(parents=True, exist_ok=True, mode=0o700)
        batch = actionable[:25]
        payload = {
            "role": "secretary", "memory": {name: self.memory.read(name)["text"] for name in ("now", "about-me")},
            "inputs": [{"id": event.event_id, "kind": event.kind, "source": event.source,
                        "item_or_goal": event.goal_id, "payload": event.payload} for event in batch],
            "instruction": "Use persisted sources for updates. Process these inputs without waiting on unrelated decisions.",
        }
        if any(self._is_periodic(event) for event in batch):
            from attention.inspection import InspectionSnapshot
            with self.store.transaction() as db:row=db.execute("SELECT value_json FROM settings WHERE key='inspection_completed_cursor'").fetchone()
            payload['inspection_facts']=InspectionSnapshot(self).build(since_cursor=json.loads(row[0]) if row else 0)
        request = RunRequest(
            run_id=str(uuid4()), goal_id="__office__", role="main", cwd=workspace,
            grant_id="__office__", fence=1, input_event_ids=[event.event_id for event in batch],
            purpose=encode(payload), profile_id=getattr(getattr(self.adapter, "profile", None), "profile_id", "current"),
            session_id=session["session_id"],
        )
        try:
            return {"started": [await self.supervisor.start(request)]}
        except ReservationDenied:
            return {"started": [], "waiting": "capacity"}
