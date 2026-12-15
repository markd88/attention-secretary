"""Human decisions persist across runs; resolving them is never a worker capability."""
import hashlib
import json
from uuid import uuid4

from attention.contracts import ActorContext, RuntimeEvent
from attention.runtime.store import encode


# User 2026-12-14 (#4): a question card is just the question. Clicking it opens the secretary chat with this start
# filled in; the user answers there, and the Host closes the card when that answer is sent. The window builds the same
# text (web/secretary.js chatPrefix), so the two must stay in step.
CHAT_PREFIX = {"zh": "回答「{question}」：", "en": "Re “{question}”: "}


def chat_prefix(question: str, language: str) -> str:
    text = " ".join(question.split())
    short = text if len(text) <= 60 else text[:60] + "…"
    return CHAT_PREFIX[language].format(question=short)


def plain_question(proposal: dict) -> bool:
    """A question the user answers in words; anything with its own buttons (delete, activation) is not."""
    return proposal.get("kind") not in {"delete_item", "goal_activation"} and proposal.get("reason") != "terminal_delivery_uncertain"


def answer_from_chat(store, prompt: str) -> list[str]:
    """The user sent a prefilled answer to the secretary: close the question it answers. Returns the closed IDs."""
    text = " ".join(prompt.split())
    with store.transaction() as connection:
        rows = [dict(row) for row in connection.execute(
            "SELECT d.decision_id,d.question,d.proposal_json,d.payload_hash FROM decisions d JOIN secretary_decisions s "
            "USING(decision_id) WHERE d.state='pending' AND s.action='clarification'")]
    closed = []
    for row in rows:
        if not plain_question(json.loads(row["proposal_json"])):
            continue
        for language in CHAT_PREFIX:
            prefix = " ".join(chat_prefix(row["question"], language).split())
            at = text.find(prefix)   # not only at the start: the box may have held an unsent draft already
            if at >= 0:
                event = DecisionService(store).resolve(row["decision_id"], {"text": text[at + len(prefix):].strip(), "via": "chat"},
                                                       ActorContext(kind="user", actor_id="terminal:secretary"), row["payload_hash"])
                with store.transaction() as connection:   # the secretary already has the answer: it was typed to it
                    connection.execute("UPDATE inbox_events SET state='processed',processed_at=? WHERE event_id=?",
                                       (store.clock.now().isoformat(), event.event_id))
                closed.append(row["decision_id"])
                break
    return closed


class DecisionService:
    def __init__(self, store):
        self.store = store

    def create(self, goal_id: str, question: str, proposal: dict) -> str:
        if not goal_id or not question.strip():
            raise ValueError("Decision requires a goal and question")
        body = encode(proposal)
        digest = hashlib.sha256(body.encode()).hexdigest()
        with self.store.transaction() as connection:
            existing = connection.execute("SELECT decision_id FROM decisions WHERE goal_id=? AND payload_hash=? AND state='pending'",
                                          (goal_id, digest)).fetchone()
            if existing:
                return existing[0]
            ident = str(uuid4())
            connection.execute("INSERT INTO decisions(decision_id,goal_id,question,proposal_json,payload_hash,created_at) VALUES (?,?,?,?,?,?)",
                               (ident, goal_id, question, body, digest, self.store.clock.now().isoformat()))
            return ident

    def resolve(self, decision_id: str, answer: dict, actor: ActorContext, expected_payload_hash: str) -> RuntimeEvent:
        if actor.kind != "user":
            raise PermissionError("Only the authenticated user may resolve a decision")
        body = encode(answer)
        with self.store.transaction() as connection:
            row = connection.execute("SELECT * FROM decisions WHERE decision_id=?", (decision_id,)).fetchone()
            if row is None or row["payload_hash"] != expected_payload_hash:
                raise ValueError("Unknown decision or changed proposal")
            source_key = "decision:" + decision_id
            def acknowledge_question():
                connection.execute("UPDATE delivery_outbox SET state='delivered',delivered_at=COALESCE(delivered_at,?) WHERE dedupe_key=?",
                                   (self.store.clock.now().isoformat(), source_key))
            if row["state"] != "pending":
                if row["answer_json"] != body or row["resolved_by"] != actor.actor_id:
                    raise ValueError("Decision already has another immutable answer")
                saved = connection.execute("SELECT * FROM inbox_events WHERE source='user' AND source_key=?", (source_key,)).fetchone()
                if saved is None:
                    raise ValueError("Resolved decision lost its durable event")
                acknowledge_question()
                return RuntimeEvent(event_id=saved["event_id"], source="user", source_key=source_key,
                                    kind=saved["kind"], goal_id=saved["goal_id"], payload=json.loads(saved["payload_json"]),
                                    created_at=saved["created_at"])
            state = "rejected" if answer.get("approved") is False else "resolved"
            connection.execute("UPDATE decisions SET state=?,answer_json=?,resolved_at=?,resolved_by=? WHERE decision_id=?",
                               (state, body, self.store.clock.now().isoformat(), actor.actor_id, decision_id))
            event = RuntimeEvent(event_id=str(uuid4()), source="user", source_key=source_key,
                                 kind="user.decision.resolved", goal_id=row["goal_id"],
                                 payload={"decision_id": decision_id, "answer": answer, "proposal_hash": expected_payload_hash},
                                 created_at=self.store.clock.now())
            self.store.ingest(event, actor)
            acknowledge_question()
            return event
