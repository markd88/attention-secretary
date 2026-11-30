"""One authoritative actionable set for the home page and desktop pet."""
import json


def actionable(host):
    with host.store.transaction() as connection:
        decisions = [dict(row) for row in connection.execute(
            "SELECT d.decision_id,s.item_id FROM decisions d LEFT JOIN secretary_decisions s ON s.decision_id=d.decision_id WHERE d.state='pending' ORDER BY d.rowid")]
        ready = []
        for row in connection.execute("SELECT id FROM business_records WHERE archived=0 AND collection='items' ORDER BY updated_at DESC,id"):
            item = host.ledger.item(row["id"])
            if item["stage"] == "result_ready":
                ready.append({"item_id": item["id"], "title": item["title"], "summary": item["summary"],
                              "next_action": item.get("next_action", "")})
    waiting = set()
    for decision in decisions:
        waiting.add("item:" + decision["item_id"] if decision["item_id"] else "decision:" + decision["decision_id"])
    waiting.update("item:" + item["item_id"] for item in ready)
    return {"decisions": decisions, "results": ready, "decision_count": len(decisions),
            "result_count": len(ready), "waiting_count": len(waiting)}
