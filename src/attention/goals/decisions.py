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


def _pending_questions(connection) -> list[dict]:
    """Open questions the user answers in words, oldest first. The Host's own (a failed run) have no
    secretary_decisions row."""
    rows = [dict(row) for row in connection.execute(
        "SELECT d.decision_id,d.goal_id,d.question,d.proposal_json,d.payload_hash,d.created_at FROM decisions d "
        "LEFT JOIN secretary_decisions s USING(decision_id) WHERE d.state='pending' "
        "AND COALESCE(s.action,'clarification')='clarification' ORDER BY d.rowid")]
    return [row for row in rows if plain_question(json.loads(row["proposal_json"]))]


def _close(store, row: dict, answer: dict) -> str:
    """Record the user's answer, which the secretary already has: it was said to it, so nothing is delivered again.
    Returns the answer's event, for when the turn it was said in fails after all."""
    with store.transaction() as connection:
        event = DecisionService(store).resolve(row["decision_id"], answer,
                                               ActorContext(kind="user", actor_id="terminal:secretary"), row["payload_hash"])
        connection.execute("UPDATE inbox_events SET state='processed',processed_at=? WHERE event_id=?",
                           (store.clock.now().isoformat(), event.event_id))
    return event.event_id


def answer_from_chat(store, prompt: str) -> list[str]:
    """The user sent prefilled answers to the secretary: close the questions they answer. Returns the answers' events.
    Each start of an answer owns the words up to the next one; with none after it (a card clicked, then another one),
    its question stays open. Questions worded the same are closed one per answer, so none disappears unanswered.
    Different ones that start the same once shortened can't be told apart here: the secretary closes the right one."""
    text = " ".join(prompt.split())
    with store.transaction() as connection:
        rows = _pending_questions(connection)
    starts = {}   # where an answer starts in the text: (its start's length, the questions it could be for)
    for row in rows:
        for language in CHAT_PREFIX:
            prefix = " ".join(chat_prefix(row["question"], language).split())
            at = text.find(prefix)   # not only at the start: the box may have held an unsent draft already
            while at >= 0:
                starts.setdefault(at, (len(prefix), []))[1].append(row)
                at = text.find(prefix, at + len(prefix))
    events, closed = [], set()
    for at, end in zip(sorted(starts), sorted(starts)[1:] + [len(text)]):
        length, candidates = starts[at]
        answer = text[at + length:end].strip()
        candidates = [row for row in candidates if row["decision_id"] not in closed]
        if answer and candidates and len({row["question"] for row in candidates}) == 1:
            closed.add(candidates[0]["decision_id"])
            events.append(_close(store, candidates[0], {"text": answer, "via": "chat"}))
    return events


def open_when_said(store, said_at: str) -> list[dict]:
    """Questions still on the user's home page that were already asked when the user said something."""
    with store.transaction() as connection:
        rows = _pending_questions(connection)
    return [{"decision_id": row["decision_id"], "question": row["question"]} for row in rows if row["created_at"] <= said_at]


def close_answered(store, decision_id: str, answer: str, source_refs: list[str]) -> dict:
    """The user answered in their own words, without the card: the secretary closes it, citing what they said. It must
    be a message the user sent after the question was asked; their words are kept with the answer."""
    if not answer.strip() or len(answer) > 4000:
        raise ValueError("Say in one line what the user answered")
    with store.transaction() as connection:
        row = next((row for row in _pending_questions(connection) if row["decision_id"] == decision_id), None)
        if row is None:
            raise PermissionError("Not an open question you can close. Only the user answers a delete confirmation or "
                                  "any other card with its own buttons, in their window.")
        for ref in source_refs:
            said = connection.execute(
                "SELECT payload_json FROM inbox_events WHERE event_id=? AND source='user' AND actor_kind='user' "
                "AND kind IN ('user.typed','user.message') AND created_at>=?", (ref, row["created_at"])).fetchone()
            if said:
                break
        else:
            raise PermissionError("Cite the user's own message that answers this question, sent after it was asked "
                                  '(read_input "latest" gives their most recent one). If they have not answered, leave it open.')
        _close(store, row, {"text": answer.strip(), "said": json.loads(said[0]).get("text", "")[:4000],
                            "source_ref": ref, "via": "secretary"})
        return row


class DecisionService:
    def __init__(self, store):
        self.store = store

    def create(self, goal_id: str, question: str, proposal: dict) -> str:
        if not goal_id or not question.strip():
            raise ValueError("Decision requires a goal and question")
        body = encode(proposal)
        digest = hashlib.sha256(body.encode()).hexdigest()
        with self.store.transaction() as connection:
            # Asked again word for word: the same card. A different question with the same proposal (often none at all)
            # is another one; it used to be taken for the first and never reached the user.
            existing = connection.execute("SELECT decision_id FROM decisions WHERE goal_id=? AND payload_hash=? AND state='pending' "
                                          "AND (question=? OR NOT ?)",
                                          (goal_id, digest, question, plain_question(proposal))).fetchone()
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
