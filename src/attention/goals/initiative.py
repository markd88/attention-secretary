"""What the secretary may do on its own initiative, and the Host's hard limits on it.

The secretary keeps track of work and never does it itself; on its own initiative it may only start a worker for an
item, within limits the Host enforces here. Work the user asked for (a call citing the user's message as requested_by)
is outside these limits. Each kind of initiative has its own boundary; today there is one, pre_research: for an item
whose first step is research, start one research worker in Attention's workspace, then stop at result_ready.

The moment the user steps in (types in the worker's tab, stops it, takes it over from the queue or declines it), the
item is theirs: the secretary takes no further initiative on it unless the user asks.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from attention.contracts import ActorContext, RuntimeEvent
from attention.runtime.store import encode

PRE_RESEARCH = "pre_research"
KINDS = {
    PRE_RESEARCH: {
        "stages": {"exploring", "planned"},   # not started yet
        "project_folder": False,              # never in the user's own project
        "follow_ups": 1,                      # one bounded nudge before the result, none after
    },
}
CLAIM_PREFIX = "initiative_claim:"
OFFER_PREFIX = "initiative_offer:"
OFFER_WAIT = timedelta(hours=24)   # decided 2026-12-10: offer first; start on your own only after a day with no answer
HOST = ActorContext(kind="host", actor_id="initiative")

PRE_RESEARCH_NOTE = (
    "〔预先调研 · Attention 固定说明〕这是秘书主动发起的一轮预先调研，用户还没参与。只做调研：搜索、读网页、整理，"
    "不做任何对外动作（发消息、提交、付款、推代码、部署），也不要往下推进别的事。"
    "把结论写成一份 Markdown 调研文档，结论放最前面，注明来源，用 save_draft 保存；"
    "然后用 report_progress(kind=result_ready) 交结果并附上文档 ID，就停下。")


class Initiatives:
    def __init__(self, host):
        self.host = host

    # ---- the user's claim on an item ---------------------------------------------------------------------------
    def claim(self, item_id: str, how: str) -> None:
        if how not in {"taken_over", "declined"}:
            raise ValueError("Unknown claim")
        with self.host.store.transaction() as connection:
            connection.execute(
                "INSERT INTO settings(key,value_json) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                (CLAIM_PREFIX + item_id, encode({"how": how, "at": self.host.clock.now().isoformat()})))

    def claimed(self, item_id: str) -> str | None:
        with self.host.store.transaction() as connection:
            row = connection.execute("SELECT value_json FROM settings WHERE key=?", (CLAIM_PREFIX + item_id,)).fetchone()
        return json.loads(row[0]).get("how") if row else None

    # ---- offering first -------------------------------------------------------------------------------------
    def offer(self, item_id: str) -> dict:
        """The secretary offered to do this item's first step. Offering again keeps the first time."""
        self.host.ledger.item(item_id)
        at = self.offered_at(item_id)
        if at is None:
            at = self.host.clock.now()
            with self.host.store.transaction() as connection:
                connection.execute("INSERT INTO settings(key,value_json) VALUES (?,?) ON CONFLICT(key) DO NOTHING",
                                   (OFFER_PREFIX + item_id, encode({"at": at.isoformat()})))
        return {"offered_at": at.isoformat(), "may_start_at": (at + OFFER_WAIT).isoformat()}

    def offered_at(self, item_id: str):
        with self.host.store.transaction() as connection:
            row = connection.execute("SELECT value_json FROM settings WHERE key=?", (OFFER_PREFIX + item_id,)).fetchone()
        return datetime.fromisoformat(json.loads(row[0])["at"]) if row else None

    def due_offers(self) -> list[str]:
        """Items offered a day or more ago, never answered, that still qualify for research on your own."""
        with self.host.store.transaction() as connection:
            keys = [row[0] for row in connection.execute("SELECT key FROM settings WHERE key LIKE ?", (OFFER_PREFIX + "%",))]
        due = []
        for key in keys:
            item_id = key[len(OFFER_PREFIX):]
            try:
                self.check(item_id)
            except (PermissionError, ValueError, KeyError):
                continue
            due.append(item_id)
        return due

    # ---- boundaries ------------------------------------------------------------------------------------------
    def check(self, item_id: str, kind: str = PRE_RESEARCH, ignore: str | None = None) -> None:
        """Refuse with a reason the secretary can act on; `ignore` is a queued execution being re-checked."""
        boundary = KINDS[kind]
        item = self.host.ledger.item(item_id)
        ask = " If the user asked for this, cite their message as requested_by."
        if self.claimed(item_id):
            raise PermissionError("The user has taken over or declined this item; take no initiative on it." + ask)
        if item.get("archived") or item["stage"] not in boundary["stages"] or item.get("capture_only"):
            raise PermissionError("On your own initiative you may only research items that are not started yet "
                                  "(exploring or planned, not capture-only)." + ask)
        if item.get("project_dir") and not boundary["project_folder"]:
            raise PermissionError("This item has a project folder; you never start work in the user's project on your "
                                  "own initiative." + ask)
        offered = self.offered_at(item_id)
        if ignore is None and offered is None:
            raise PermissionError("Offer the first step to the user first (offer_first_step) and wait for their answer; "
                                  "you may start on your own only if they haven't answered in 24 hours." + ask)
        if ignore is None and self.host.clock.now() - offered < OFFER_WAIT:
            raise PermissionError("You offered this less than 24 hours ago; wait for the user's answer (until "
                                  + (offered + OFFER_WAIT).isoformat() + ")." + ask)
        session = self.host._task_session(item_id, include_stopped=True)
        if (session is not None and session["execution_id"] != ignore) or any(
                execution["execution_id"] != ignore for execution in self.queue() if execution["item_id"] == item_id):
            raise PermissionError("This item already has a session; your own initiative covers only the first round of "
                                  "research. Use continue_execution for a follow-up the user asked for." + ask)

    # ---- capacity and queue ----------------------------------------------------------------------------------
    def own_running(self) -> int:
        """Workers the secretary started and the user hasn't stepped into (the user's own don't count)."""
        with self.host.store.transaction() as connection:
            return connection.execute(
                "SELECT COUNT(*) FROM quota_reservations WHERE released_at IS NULL AND role='worker'").fetchone()[0]

    def has_room(self) -> bool:
        return self.own_running() < self.host.supervisor.quota.settings.worker_limit

    def queue(self) -> list[dict]:
        with self.host.store.transaction() as connection:
            rows = connection.execute("SELECT execution_id FROM executions WHERE state='queued'").fetchall()
        queued = [self.host.executions.get(row[0]) for row in rows]
        return sorted(queued, key=lambda execution: (execution["capabilities"].get("queued_at", ""), execution["execution_id"]))

    def position(self, execution_id: str) -> int | None:
        for index, execution in enumerate(self.queue(), 1):
            if execution["execution_id"] == execution_id:
                return index
        return None

    def enqueue(self, execution: dict) -> int:
        self._update(execution, state="queued", queued_at=self.host.clock.now().isoformat())
        return self.position(execution["execution_id"])

    async def start_queued(self) -> list[str]:
        """Start queued research, oldest first, while the secretary has room; withdraw what no longer qualifies."""
        started = []
        for execution in self.queue():
            if not self.has_room():
                break
            try:
                self.check(execution["item_id"], execution["capabilities"].get("initiative", PRE_RESEARCH),
                           ignore=execution["execution_id"])
            except (PermissionError, ValueError) as reason:
                self.retire(execution)
                self.notify(execution["item_id"], "withdrawn", str(reason).split(" If the user")[0])
                continue
            self._update(execution, state="registered")
            await self.host._launch_execution(self.host.executions.get(execution["execution_id"]),
                                              execution["handoff"]["objective"], fresh=True)
            started.append(execution["execution_id"])
        return started

    def retire(self, execution: dict) -> None:
        with self.host.store.transaction() as connection:
            connection.execute("UPDATE executions SET state='stopped',locator_json=?,updated_at=? WHERE execution_id=?",
                               (encode({**execution["locator"], "retired": True}), self.host.clock.now().isoformat(),
                                execution["execution_id"]))

    # ---- follow-ups and results ------------------------------------------------------------------------------
    def allow_follow_up(self, execution: dict) -> None:
        """Before its result an initiative worker may get one bounded nudge; after it, or once the user stepped in, none."""
        capabilities = execution["capabilities"]
        kind = capabilities.get("initiative")
        if not kind:
            return
        if self.claimed(execution["item_id"]) or capabilities.get("delivered"):
            raise PermissionError("This research was started on your own initiative and has delivered (or the user "
                                  "stepped in); continue only when the user asks, citing their message as requested_by.")
        if capabilities.get("follow_ups", 0) >= KINDS[kind]["follow_ups"]:
            raise PermissionError("You already followed up once on this research; wait for its result or ask the user.")
        self._update(execution, follow_ups=capabilities.get("follow_ups", 0) + 1)

    def on_result(self, execution: dict) -> None:
        """An initiative worker delivered: the item waits for the user, and the worker gives its slot back."""
        if not execution["capabilities"].get("initiative") or execution["capabilities"].get("delivered"):
            return
        self._update(execution, delivered=True)
        ledger = self.host.ledger
        with self.host.store.transaction() as connection:
            record = ledger.record(execution["item_id"])
            # The user finished or deleted the item meanwhile: their decision stands, the result stays with the task.
            # The user took over and is reading it in the terminal: not waiting for them on the home page.
            if (not record["archived"] and record["data"].get("stage") != "completed"
                    and not self.host.user_turn(execution["execution_id"])):
                body = {**record["data"], "stage": "result_ready"}
                ledger._write(connection, execution["item_id"], "items", body, HOST, [execution["execution_id"]])
        self.host.terminals.request_close(execution["execution_id"])   # a terminal the user talked in stays open

    # ---- the user stepping in --------------------------------------------------------------------------------
    def user_typed(self, execution_id: str) -> None:
        execution = self._initiative(execution_id)
        if execution and not self.claimed(execution["item_id"]):
            self.claim(execution["item_id"], "taken_over")
            self.notify(execution["item_id"], "taken_over")

    def user_closed(self, execution_id: str) -> None:
        execution = self._initiative(execution_id)
        if execution and not execution["capabilities"].get("delivered") and not self.claimed(execution["item_id"]):
            self.claim(execution["item_id"], "declined")
            self.notify(execution["item_id"], "declined")

    async def take_over(self, item_id: str) -> str:
        """The user's 我来接手 on queued research: start it now as theirs."""
        execution = self._queued(item_id)
        self.claim(item_id, "taken_over")
        self._update(execution, state="registered")
        await self.host._launch_execution(self.host.executions.get(execution["execution_id"]),
                                          execution["handoff"]["objective"], fresh=True, user_initiated=True)
        self.notify(item_id, "taken_over")
        return execution["execution_id"]

    def decline(self, item_id: str) -> None:
        """不用调研 (queued) or 停下 (running): the item is the user's, nothing more happens on its own."""
        for execution in self.queue():
            if execution["item_id"] == item_id:
                self.retire(execution)
        session = self.host._task_session(item_id)
        if session is not None and session["capabilities"].get("initiative"):
            self.host.terminals.stop(session["execution_id"])
        self.claim(item_id, "declined")
        self.notify(item_id, "declined")

    # ---- what the window shows -------------------------------------------------------------------------------
    def view(self, item_id: str) -> dict | None:
        if self.claimed(item_id):
            return None
        for execution in self.queue():
            if execution["item_id"] == item_id:
                return {"state": "queued", "position": self.position(execution["execution_id"]),
                        "execution_id": execution["execution_id"]}
        session = self.host._task_session(item_id)
        if (session is not None and session["capabilities"].get("initiative") and not session["capabilities"].get("delivered")
                and session["state"] not in {"stopped", "result_ready"}):
            return {"state": "running", "started_at": session["created_at"], "execution_id": session["execution_id"]}
        return None

    def notify(self, item_id: str, what: str, reason: str = "") -> None:
        """Tell the secretary what happened to its initiative (Host input, not the user's words)."""
        from uuid import uuid4
        title = self.host.ledger.item(item_id)["title"]
        self.host.store.ingest(RuntimeEvent(
            event_id=str(uuid4()), source="host", source_key=f"initiative:{item_id}:{what}:{uuid4()}",
            kind="initiative.update", goal_id="__office__",
            payload={"item_id": item_id, "title": title, "what": what, "reason": reason},
            created_at=self.host.clock.now()), HOST)

    # ---- helpers ---------------------------------------------------------------------------------------------
    def _initiative(self, execution_id: str) -> dict | None:
        try:
            execution = self.host.executions.get(execution_id)
        except ValueError:
            return None
        return execution if execution["capabilities"].get("initiative") else None

    def _queued(self, item_id: str) -> dict:
        for execution in self.queue():
            if execution["item_id"] == item_id:
                return execution
        raise ValueError("Nothing is queued for this item")

    def _update(self, execution: dict, state: str | None = None, **capabilities) -> None:
        current = self.host.executions.get(execution["execution_id"])
        with self.host.store.transaction() as connection:
            connection.execute(
                "UPDATE executions SET capabilities_json=?,state=COALESCE(?,state),updated_at=? WHERE execution_id=?",
                (encode({**current["capabilities"], **capabilities}), state, self.host.clock.now().isoformat(),
                 execution["execution_id"]))
