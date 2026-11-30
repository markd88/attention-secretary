"""Host-authenticated user ingress. CLI/tool user frames never enter this route."""
from uuid import uuid4

from attention.contracts import ActorContext, RuntimeEvent
from attention.runtime.store import RuntimeStore


class Inbox:
    def __init__(self, store: RuntimeStore):
        self.store = store

    def receive_user_message(self, text: str, actor: ActorContext, goal_id: str | None = None,
                             idempotency_key: str | None = None) -> str:
        if actor.kind != "user":
            raise PermissionError("Only authenticated user ingress may create a user message")
        if not isinstance(text, str) or not text.strip() or len(text.encode("utf-8")) > 4 * 1024 * 1024:
            raise ValueError("User message is empty or exceeds 4 MiB")
        ident = str(uuid4())
        event = RuntimeEvent(event_id=ident, source="user", source_key=idempotency_key or ident,
                             kind="user.message", goal_id=goal_id, payload={"text": text},
                             created_at=self.store.clock.now())
        return self.store.ingest(event, actor)
