"""Deleting an item for good.

The secretary's side goes: the item's record and history, its follow-ups, Today marks, research claims, progress
questions and pending decisions, and the user's messages about it. The task's own side stays: its executions (stopped),
what they made, and the project folder. Only the user deletes; the secretary can only ask, and the window puts the confirmation in front of them.
"""
from __future__ import annotations

import json
import logging

from attention.contracts import ActorContext
from attention.followups import FollowUps
from attention.goals.initiative import CLAIM_PREFIX
from attention.progress_requests import PREFIX as PROGRESS_PREFIX
from attention.runtime.task_messages import TaskMessages
from attention.today import TodayMarks

LEFTOVERS_DONE_KEY = "migration:closed_items_deleted"
LOG = logging.getLogger(__name__)


def delete_item(host, item_id: str, expected_revision: int, actor: ActorContext) -> dict:
    """Erase the item and the secretary's notes about it in one transaction, and mark its executions to be stopped.

    The caller then awaits host.stop_item_executions(item_id, actor); a crash in between is finished on the next tick."""
    with host.store.transaction() as connection:
        result = host.ledger.delete_item(item_id, expected_revision, actor)
        _forget(host, connection, item_id)
        connection.execute("INSERT INTO settings(key,value_json) VALUES (?,?) "
                           "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                           ("pending_item_stop:" + item_id, json.dumps({"item_id": item_id})))
    host.memory.forget(item_id)
    return result


def _forget(host, connection, item_id: str) -> None:
    FollowUps.forget(connection, item_id)
    connection.execute("DELETE FROM settings WHERE key=?", (CLAIM_PREFIX + item_id,))
    connection.execute("DELETE FROM settings WHERE key LIKE ? AND json_extract(value_json,'$.item_id')=?",
                       (PROGRESS_PREFIX + "%", item_id))
    TaskMessages.forget_item(connection, item_id)
    TodayMarks(host.store, host.clock).clear(item_id)
    # Questions about the item: the card the user just answered as well as any still waiting.
    decisions = [row[0] for row in connection.execute(
        "SELECT decision_id FROM secretary_decisions WHERE item_id=?", (item_id,))]
    connection.execute("DELETE FROM secretary_decisions WHERE item_id=?", (item_id,))
    for decision_id in decisions:
        connection.execute("UPDATE decisions SET state='rejected' WHERE decision_id=? AND state='pending'", (decision_id,))
        connection.execute("DELETE FROM delivery_outbox WHERE dedupe_key=?", ("decision:" + decision_id,))
    # Decisions an executor of the item asked (its run failures, its questions).
    connection.execute("UPDATE decisions SET state='rejected' WHERE state='pending' AND goal_id IN "
                       "(SELECT execution_id FROM executions WHERE item_id=?)", (item_id,))
    # The user's own edits of the item, kept as the sources of its (now erased) history. Ones not yet handled stay:
    # the secretary may already be delivering them.
    connection.execute("DELETE FROM inbox_events WHERE goal_id=? AND state IN ('processed','ignored')", (item_id,))


def delete_closed_leftovers(host) -> int:
    """Items cancelled or removed before there was a real delete are deleted as the service starts. Returns how many.

    It runs until every one is gone: one that fails is logged and tried again on the next start, and never keeps the
    service from starting."""
    actor = ActorContext(kind="user", actor_id="upgrade")
    with host.store.transaction() as connection:
        if connection.execute("SELECT 1 FROM settings WHERE key=?", (LEFTOVERS_DONE_KEY,)).fetchone():
            return 0
        rows = connection.execute(
            "SELECT id,revision FROM business_records WHERE collection='items' AND json_extract(body_json,'$.deleted') IS NULL "
            "AND (archived=1 OR json_extract(body_json,'$.stage')='cancelled')").fetchall()
    deleted = failed = 0
    for row in rows:
        try:
            delete_item(host, row["id"], row["revision"], actor)
            deleted += 1
        except Exception:   # noqa: BLE001 - any failure: leave this one for the next start
            failed += 1
            LOG.exception("Could not delete an old cancelled or removed item; will retry on the next start")
    if not failed:
        with host.store.transaction() as connection:
            connection.execute("INSERT OR IGNORE INTO settings(key,value_json) VALUES (?,'true')", (LEFTOVERS_DONE_KEY,))
    return deleted


def request_delete(host, item_id: str, source_refs: list[str]) -> dict:
    """The secretary's way to delete: on the user's own words, ask the user to confirm. The window opens the dialog right
    where they are (the card in 需要你拍板 is the fallback)."""
    from attention.delivery import DeliveryService
    from attention.i18n import tr
    host.ledger._require_user_word(source_refs, "delete an item")
    item = host.ledger.item(item_id)
    if item["archived"]:
        raise ValueError("This item was already deleted")
    question = tr("彻底删除「{title}」？", title=item["title"])
    # One transaction: a card that exists is always linked to its item, so deleting the item clears it.
    with host.store.transaction() as connection:
        decision_id = host.decisions.create("__office__", question, {"kind": "delete_item", "item_id": item_id, "title": item["title"]})
        DeliveryService(host.store).enqueue("__office__", {"kind": "decision", "text": question, "decision_id": decision_id},
                                            "decision:" + decision_id)
        connection.execute("INSERT OR IGNORE INTO secretary_decisions(decision_id,item_id,action) VALUES (?,?,'delete')",
                           (decision_id, item_id))
    return {"decision_id": decision_id, "status": "waiting_user",
            "next": "Nothing is deleted yet. A confirmation dialog is open in the user's window; in one short sentence, "
                    "tell them to click 「彻底删除」 there and that it can't be undone. It deletes only if they click it."}


def confirm_requested_delete(host, decision_id: str, answer: dict, actor: ActorContext) -> str | None:
    """The user answered a delete card: on 彻底删除, delete the item. Returns the deleted item's id, if any."""
    with host.store.transaction() as connection:
        row = connection.execute("SELECT proposal_json FROM decisions WHERE decision_id=?", (decision_id,)).fetchone()
    proposal = json.loads(row[0]) if row else {}
    if proposal.get("kind") != "delete_item" or answer.get("approved") is not True:
        return None
    item = host.ledger.item(proposal["item_id"])
    if item.get("deleted"):
        return None
    delete_item(host, item["id"], item["revision"], actor)
    return item["id"]
