"""Integration failures at the real Host boundaries; only the model is scripted."""
import asyncio

from attention.contracts import ActorContext, RuntimeEvent
from secretary_host import make_host, settle

USER = ActorContext(kind="user", actor_id="ui")


def test_transport_failure_retries_once_then_waits_without_losing_input(case, store):
    host, model = make_host(case, store, activate=False)
    async def failing(request, context):
        model.calls.append(request)
        raise OSError("synthetic transient transport failure")
        yield
    model.run = failing
    event = RuntimeEvent(event_id="user-input", source="user", source_key="input-1", kind="user.message",
                         payload={"text":"Preserve my request"}, created_at=case.clock.now())
    store.ingest(event, USER)
    asyncio.run(settle(host, 8))
    assert len(model.calls) == 2
    assert {request.goal_id for request in model.calls} == {"__office__"}
    with store.transaction() as connection:
        assert connection.execute("SELECT state FROM inbox_events WHERE event_id='user-input'").fetchone()[0] == "pending"
        assert connection.execute("SELECT COUNT(*) FROM decisions WHERE state='pending'").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM quota_reservations").fetchone()[0] == 2
