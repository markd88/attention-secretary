"""Canonical secretary data, provenance, import and optimistic updates."""
import json
import sqlite3
from pathlib import Path

import pytest

from attention.business.ledger import Ledger
from attention.contracts import ActorContext
from attention.runtime.store import RuntimeStore
from factories import new_event


USER = ActorContext(kind="user", actor_id="ui")


def source(store, text="A new idea"):
    event = new_event("user.message", payload={"text": text})
    store.ingest(event, USER)
    return event.event_id


def test_create_idea_without_task_form_and_preserve_input(store):
    ledger = Ledger(store)
    event_id = source(store)
    item = ledger.create_item({"title": "Creator marketing"}, USER, [event_id])
    assert item["kind"] == "idea"
    assert item["stage"] == "exploring"
    assert item["next_action"] == ""
    assert ledger.history(item["id"])[0]["source_refs"] == [event_id]
    assert ledger.list_items(query="Creator")["total"] == 1


def test_stale_update_does_not_overwrite_newer_work(store):
    ledger = Ledger(store)
    ref = source(store)
    item = ledger.create_item({"title": "Idea"}, USER, [ref])
    changed = ledger.update_item(item["id"], {"next_action": "Research"}, 1, USER, [ref])
    assert changed["revision"] == 2
    with pytest.raises(ValueError, match="revision"):
        ledger.update_item(item["id"], {"next_action": "Overwrite"}, 1, USER, [ref])
    assert ledger.item(item["id"])["next_action"] == "Research"
    assert len(ledger.history(item["id"])) == 2


def test_source_reference_must_exist_and_worker_cannot_write(store):
    ledger = Ledger(store)
    with pytest.raises(ValueError, match="captured"):
        ledger.create_item({"title": "Unproven"}, USER, ["invented"])
    ref = source(store)
    with pytest.raises(PermissionError, match="reporters"):
        ledger.create_item(
            {"title": "Worker edit"}, ActorContext(kind="worker", actor_id="w", run_id="r"), [ref]
        )
    assert ledger.list_items()["total"] == 0


def test_secretary_cannot_claim_user_acceptance(store):
    ledger = Ledger(store)
    ref = source(store)
    with store.transaction() as connection:
        connection.execute(
            "INSERT INTO runs(run_id,goal_id,role,grant_id,fence,state) "
            "VALUES ('main-run','__office__','main','office',1,'running')"
        )
        # The user's message is old: it cannot stand for "the user just said it is done".
        connection.execute("UPDATE inbox_events SET created_at='2000-01-01T00:00:00+00:00' WHERE event_id=?", (ref,))
    actor = ActorContext(kind="main", actor_id="main", run_id="main-run")
    item = ledger.create_item({"title": "Draft"}, actor, [ref])
    with pytest.raises(PermissionError, match="Only the user can mark work done"):
        ledger.update_item(item["id"], {"stage": "completed"}, 1, actor, [ref])
    with pytest.raises(PermissionError, match="Only the user can mark work done"):
        ledger.update_item(item["id"], {"stage": "completed"}, 1, actor, [item["id"]])  # not a user message at all
    with pytest.raises(PermissionError, match="Only the user can mark work done"):
        ledger.create_item({"title": "Done already", "stage": "completed"}, actor, [ref])
    assert ledger.item(item["id"])["stage"] == "exploring"


def test_secretary_may_record_completion_on_the_users_recent_word(store):
    ledger = Ledger(store)
    with store.transaction() as connection:
        connection.execute(
            "INSERT INTO runs(run_id,goal_id,role,grant_id,fence,state) "
            "VALUES ('main-run','__office__','main','office',1,'running')"
        )
    actor = ActorContext(kind="main", actor_id="main", run_id="main-run")
    item = ledger.create_item({"title": "周报"}, actor, [source(store)])
    said = new_event("user.typed", payload={"text": "周报交了", "terminal": "secretary"})
    store.ingest(said, ActorContext(kind="user", actor_id="terminal:secretary"))
    with pytest.raises(PermissionError, match="周报交了"):  # the refusal shows the user's recent words to cite
        ledger.update_item(item["id"], {"stage": "completed"}, 1, actor, [item["id"]])
    assert ledger.update_item(item["id"], {"stage": "completed"}, 1, actor, [said.event_id])["stage"] == "completed"


def test_knowledge_correction_preserves_versions_and_provenance(store):
    ledger = Ledger(store)
    ref = source(store, "Prefer concise daily summaries")
    saved = ledger.save_knowledge("Preference", "Brief summaries", "personal", [ref], USER)
    corrected = ledger.save_knowledge(
        "Preference", "Brief summaries with evidence", "personal", [ref], USER, saved["id"], 1
    )
    assert corrected["revision"] == 2
    history = ledger.history(saved["id"])
    assert history[1]["data"]["content"] == "Brief summaries"
    assert ledger.search_knowledge("evidence")[0]["id"] == saved["id"]
    assert ledger.search_knowledge("%") == []


def test_the_windows_list_leaves_out_done_and_cancelled_work(store):
    ledger = Ledger(store)
    event_id = source(store)
    for title, stage in (("还在做", "in_progress"), ("做完了", "completed"), ("不做了", "cancelled")):
        ledger.create_item({"title": title, "stage": stage}, USER, [event_id])
    assert ledger.list_items()["total"] == 3                                   # the secretary still sees everything
    page = ledger.list_items(open_only=True)
    assert page["total"] == 1 and [item["title"] for item in page["items"]] == ["还在做"]
