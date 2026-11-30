"""Breaks caught: user-message loss, content trimming and worker-forged human input."""
import pytest

from conftest import component
from attention.contracts import ActorContext

USER = ActorContext(kind="user", actor_id="ui", run_id=None)


def test_user_message_preserves_original_and_deduplicates(store):
    inbox = component("attention.runtime.inbox").Inbox(store)
    text = "  original message\nwith context  "
    first = inbox.receive_user_message(text, USER, goal_id="g1", idempotency_key="m1")
    assert inbox.receive_user_message(text, USER, goal_id="g1", idempotency_key="m1") == first
    assert store.pending("g1")[0].payload["text"] == text


def test_empty_user_message_rejected(store):
    inbox = component("attention.runtime.inbox").Inbox(store)
    with pytest.raises(ValueError):
        inbox.receive_user_message(" \n", USER, idempotency_key="m1")
    assert store.pending() == []


def test_worker_cannot_create_user_message(store):
    inbox = component("attention.runtime.inbox").Inbox(store)
    with pytest.raises(PermissionError):
        inbox.receive_user_message("approve", ActorContext(kind="worker", actor_id="w1", run_id="r1"), idempotency_key="m1")
    assert store.pending() == []


def test_large_message_rejected_without_partial_ingestion(store):
    inbox = component("attention.runtime.inbox").Inbox(store)
    with pytest.raises(ValueError):
        inbox.receive_user_message("x" * (4 * 1024 * 1024 + 1), USER, idempotency_key="m1")
    assert store.pending() == []
