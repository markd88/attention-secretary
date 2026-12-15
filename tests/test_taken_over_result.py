"""User 2026-12-14: after the user took over a task and talked with its executor, the item stayed "result ready" on the
home page. A result the user is already looking at (in the task's terminal) is not waiting for them."""
from pathlib import Path

from attention.api.actionable import actionable
from attention.contracts import ActorContext
from test_progress_requests import fixture

ROOT = Path(__file__).resolve().parents[1]


def worker_terminal(terminal):
    terminal.role, terminal.injected = "worker", []
    return terminal


def set_stage(host, item, stage):
    data = host.ledger.record(item["id"])["data"]
    with host.store.transaction() as db:
        host.ledger._write(db, item["id"], "items", {**data, "stage": stage}, ActorContext(kind="host", actor_id="test"), [])


def on_home(host, item):
    return any(entry["item_id"] == item["id"] for entry in actionable(host)["results"])


def test_talking_in_the_task_terminal_takes_a_waiting_result_off_the_home_page(case):
    host, item, ident, sec, worker, terminal = fixture(case)
    try:
        set_stage(host, item, "result_ready")
        assert on_home(host, item)
        host.terminals._record_prompt(worker_terminal(terminal), "Zoom 也能用吗？", host_typed=False)
        assert host.ledger.item(item["id"])["stage"] == "in_progress"
        assert not on_home(host, item)
    finally:
        host.terminals.terminals.clear(); host.store.close()


def test_a_result_from_a_turn_the_user_started_does_not_go_back_to_the_home_page(case):
    host, item, ident, sec, worker, terminal = fixture(case)
    try:
        host.terminals._record_prompt(worker_terminal(terminal), "帮我比较一下", host_typed=False)
        report = host._report_progress(worker, "result_ready", "比较好了", "r1")
        synced = host.progress_requests.sync_status(sec, ident, report["report_id"])
        assert synced["item"]["stage"] == "in_progress" and synced["item"]["summary"] == "比较好了"
        assert not on_home(host, item)
    finally:
        host.terminals.terminals.clear(); host.store.close()


def test_a_result_from_work_the_host_handed_over_still_waits_for_the_user(case):
    host, item, ident, sec, worker, terminal = fixture(case)
    try:
        host.terminals._record_prompt(worker_terminal(terminal), "先看一下", host_typed=False)
        host.turn_started(ident, by_user=False)            # the secretary sent it new work afterwards
        report = host._report_progress(worker, "result_ready", "做完了", "r2")
        assert host.progress_requests.sync_status(sec, ident, report["report_id"])["item"]["stage"] == "result_ready"
        assert on_home(host, item)
    finally:
        host.terminals.terminals.clear(); host.store.close()


def test_host_typing_into_a_terminal_counts_as_the_host_starting_the_turn():
    source = (ROOT / "src/attention/agents/terminals.py").read_text()
    inject = source.split("    async def inject(", 1)[1].split("\n    async def ", 1)[0]
    assert "_turn_by(terminal, user=False)" in inject
    codex_enter = source.split("No submit hook: real text typed before an Enter starts a turn", 1)[1].split("terminal.typed, terminal.user_draft_pending", 1)[0]
    assert "_turn_by(terminal, user=True)" in codex_enter
