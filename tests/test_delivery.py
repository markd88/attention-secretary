"""Breaks caught: repeated interruptions and rerunning work to retry notification."""
from conftest import component
from attention.contracts import ActorContext


def test_duplicate_question_not_repeated(store):
    delivery = component("attention.delivery").DeliveryService(store)
    first = delivery.enqueue("g1", {"text": "Need a decision", "kind": "decision"}, "question-1")
    assert delivery.enqueue("g1", {"text": "Need a decision", "kind": "decision"}, "question-1") == first
    assert len(delivery.pending()) == 1


def test_notification_retry_no_research_rerun(store):
    delivery = component("attention.delivery").DeliveryService(store)
    delivery.enqueue("g1", {"text": "Result ready", "kind": "result"}, "result-1")
    assert delivery.pending() == delivery.pending()
    with store.transaction() as connection:
        assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0


def test_delivery_ack_does_not_complete_goal(store):
    delivery = component("attention.delivery").DeliveryService(store)
    first = delivery.enqueue("g1", {"text": "Result ready"}, "result-1")
    delivery.ack(first, ActorContext(kind="user", actor_id="ui", run_id=None))
    assert delivery.pending() == []
    with store.transaction() as connection:
        assert connection.execute("SELECT COUNT(*) FROM goal_contracts").fetchone()[0] == 0


def test_repeating_decision_only_enqueues_one_question(case, store):
    import asyncio
    from uuid import uuid4
    from attention.contracts import RuntimeEvent
    from attention.runtime.inbox import Inbox
    from secretary_host import make_host, settle
    host, model = make_host(case, store, activate=False)
    async def asking(request, context):
        model.calls.append(request)
        for _ in range(2):
            result = await host.dispatcher.call(context, "request_decision", {"question": "Which activity?", "proposal": {"kind": "clarification"}})
            assert result["status"] == "ok", result
        yield RuntimeEvent(event_id=str(uuid4()), source="agent", source_key=request.run_id + ":result", kind="run.finished",
                           goal_id=request.goal_id, run_id=request.run_id, sequence=0,
                           payload={"status": "success", "fence": context.fence}, created_at=case.clock.now())
    model.run = asking
    Inbox(store).receive_user_message("Help me choose", ActorContext(kind="user", actor_id="ui"), None)
    asyncio.run(settle(host))
    assert len(model.calls) == 1
    pending = component("attention.delivery").DeliveryService(store).pending()
    assert len(pending) == 1
    assert pending[0]["message"]["kind"] == "decision"