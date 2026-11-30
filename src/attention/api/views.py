"""Read-only joins: canonical business facts plus operational runtime, never inference."""
import json


class ViewService:
    def __init__(self, store):
        self.store = store

    def snapshot(self):
        with self.store.transaction() as connection:
            goals = [dict(row) for row in connection.execute("SELECT goal_id,task_id,state,fence FROM goal_contracts ORDER BY rowid")]
            for goal in goals:
                checkpoint = self.store.get_checkpoint(goal["goal_id"]) or {}
                goal["waiting_reason"] = checkpoint.get("waiting_reason")
            decisions = [dict(row) for row in connection.execute(
                "SELECT d.decision_id,d.goal_id,d.question,d.proposal_json,d.payload_hash,d.state,s.item_id FROM decisions d "
                "LEFT JOIN secretary_decisions s ON s.decision_id=d.decision_id WHERE d.state='pending' ORDER BY d.rowid")]
            runs = [dict(row) for row in connection.execute("SELECT run_id,goal_id,role,worker_id,state,session_id,purpose FROM runs ORDER BY rowid DESC LIMIT 100")]
            active_count = connection.execute("SELECT COUNT(*) FROM runs WHERE state IN ('queued','running')").fetchone()[0]
            blocks = [dict(row) for row in connection.execute("SELECT block_id,goal_id,task_id,actor_kind,start_at,end_at,confidence FROM work_blocks ORDER BY start_at")]
            artifacts = [dict(row) for row in connection.execute("SELECT artifact_id,goal_id,run_id,kind,validation_json,created_at FROM artifacts ORDER BY rowid DESC LIMIT 100")]
            deliveries = [dict(row) for row in connection.execute("SELECT message_id,goal_id,state,created_at,delivered_at FROM delivery_outbox ORDER BY rowid DESC LIMIT 100")]
            settings = connection.execute("SELECT value_json FROM settings WHERE key='runtime_settings'").fetchone()
            message_rows = connection.execute("SELECT rowid AS cursor,event_id,source,kind,run_id,payload_json,state,created_at FROM inbox_events WHERE "
                                              "(source='user' AND kind='user.message') OR (source='agent' AND kind='run.finished') ORDER BY rowid DESC LIMIT 100").fetchall()
        messages = []
        for row in reversed(message_rows):
            payload = json.loads(row["payload_json"])
            text = payload.get("text") if row["source"] == "user" else payload.get("result")
            if text:
                messages.append({"id": row["event_id"], "cursor": row["cursor"], "run_id": row["run_id"],
                                 "role": "user" if row["source"] == "user" else "assistant",
                                 "text": text, "state": row["state"], "created_at": row["created_at"]})
        for decision in decisions:
            decision["proposal"] = json.loads(decision.pop("proposal_json"))
        for artifact in artifacts:
            artifact["validation"] = json.loads(artifact.pop("validation_json"))
        state = "running" if active_count else "idle"
        return {"goals": goals, "decisions": decisions, "runs": runs, "work_blocks": blocks,
                "messages": messages, "artifacts": artifacts, "deliveries": deliveries,
                "settings": json.loads(settings[0]) if settings else {},
                "service": {"state": state, "live_engine_verified": False}}
