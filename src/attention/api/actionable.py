"""One authoritative actionable set for the home page and desktop pet."""
import json

from attention.goals.decisions import plain_question


def actionable(host):
    with host.store.transaction() as connection:
        decisions = [dict(row) for row in connection.execute(
            "SELECT d.decision_id,d.question,d.proposal_json,s.item_id,s.action FROM decisions d LEFT JOIN secretary_decisions s ON s.decision_id=d.decision_id WHERE d.state='pending' ORDER BY d.rowid")]
        questions, chat = {}, {}
        for decision in decisions:
            proposal, action = json.loads(decision.pop("proposal_json")), decision.pop("action")
            question = decision.pop("question")
            questions.setdefault(decision["item_id"], question)
            if action == "clarification" and plain_question(proposal):
                chat.setdefault(decision["item_id"], question)   # answered in the secretary chat (#4)
        ready = []
        waiting_items = []
        for row in connection.execute("SELECT id FROM business_records WHERE archived=0 AND collection='items' ORDER BY updated_at DESC,id"):
            item = host.ledger.item(row["id"])
            if item["stage"] == "result_ready":
                ready.append({"item_id": item["id"], "title": item["title"], "summary": item["summary"],
                              "next_action": item.get("next_action", "")})
            if item["stage"] != "completed" and (item["id"] in questions or item["stage"] == "result_ready"):
                entry = {"item_id": item["id"], "title": item["title"],
                         "description": questions.get(item["id"]) or item.get("next_action", "")}
                if item["id"] in chat and chat[item["id"]] == questions[item["id"]]:   # the one the row shows
                    entry["question"] = chat[item["id"]]
                waiting_items.append(entry)
    waiting = set()
    for decision in decisions:
        waiting.add("item:" + decision["item_id"] if decision["item_id"] else "decision:" + decision["decision_id"])
    waiting.update("item:" + item["item_id"] for item in ready)
    return {"waiting_items": waiting_items, "decisions": decisions, "results": ready, "decision_count": len(decisions),
            "result_count": len(ready), "waiting_count": len(waiting)}
