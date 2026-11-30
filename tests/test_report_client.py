"""Offline reports survive outages, preserve identity and avoid raw transcript reads."""
import json

import pytest

from attention.agents.report_client import ReportClient


def client(tmp_path):
    config = tmp_path / "reporter.json"
    config.write_text(json.dumps({
        "token": "synthetic-reporting-capability-" * 2,
        "execution_id": "test-execution", "endpoint_file": str(tmp_path / "endpoint.json"),
        "initial_sequence": 3,
    }))
    config.chmod(0o600)
    return ReportClient(config)


def test_report_survives_client_restart_without_duplicate_sequence(tmp_path):
    first = client(tmp_path)
    body = first.enqueue("milestone", "Mapped options", "event-one")
    assert body["sequence"] == 4
    assert first.flush() == {"delivered": 0, "pending": 1}
    first.close()
    second = ReportClient(tmp_path / "reporter.json")
    try:
        repeated = second.enqueue("milestone", "Mapped options", "event-one")
        assert repeated == body
        assert second.enqueue("result_ready", "Draft ready", "event-two")["sequence"] == 5
        assert second.flush()["pending"] == 2
    finally:
        second.close()


def test_delivery_acknowledgement_is_required_to_remove_pending_report(tmp_path, monkeypatch):
    reporter = client(tmp_path)
    try:
        reporter.enqueue("blocked", "Need one decision", "one")
        calls = []
        def deliver(route, body):
            calls.append((route, body))
            return {"report_id": "report-one", "duplicate": False}
        monkeypatch.setattr(reporter, "request", deliver)
        assert reporter.flush() == {"delivered": 1, "pending": 0}
        assert reporter.flush() == {"delivered": 0, "pending": 0}
        assert len(calls) == 1
        assert calls[0][0] == "/v1/reporting/progress"
    finally:
        reporter.close()


def test_hook_extracts_only_structured_summary_not_full_response(tmp_path):
    reporter = client(tmp_path)
    try:
        output = reporter.hook({
            "session_id": "fixture-session", "hook_event_name": "Stop",
            "last_assistant_message": (
                "Long implementation details that stay in this session.\n"
                '<secretary-update>{"kind":"milestone","summary":"Direction narrowed",'
                '"next_action":"Validate one assumption","evidence":[]}</secretary-update>'
            ),
        }, "claude")
        assert output == {}
        row = reporter.connection.execute("SELECT body FROM outbox").fetchone()
        saved = json.loads(row[0])
        assert saved["summary"] == "Direction narrowed"
        assert "Long implementation" not in row[0]
    finally:
        reporter.close()


def test_missing_summary_requests_only_one_claude_followup(tmp_path):
    reporter = client(tmp_path)
    try:
        payload = {"session_id": "fixture", "hook_event_name": "Stop", "last_assistant_message": "Finished"}
        assert reporter.hook(payload, "claude")["decision"] == "block"
        assert reporter.hook({**payload, "stop_hook_active": True}, "claude") == {}
        assert reporter.connection.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 1
    finally:
        reporter.close()


def test_wrong_workspace_or_session_is_not_reported(tmp_path):
    reporter = client(tmp_path)
    try:
        reporter.config["workspace"] = str(tmp_path / "approved")
        reporter.config["session_id"] = "owned"
        with pytest.raises(PermissionError, match="workspace"):
            reporter.hook({"cwd": str(tmp_path / "other"), "session_id": "owned"}, "claude")
        with pytest.raises(PermissionError, match="session"):
            reporter.hook({"cwd": str(tmp_path / "approved"), "session_id": "other"}, "claude")
        assert reporter.connection.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 0
    finally:
        reporter.close()


def test_remote_endpoint_cannot_receive_reporting_capability(tmp_path):
    reporter = client(tmp_path)
    try:
        endpoint = tmp_path / "endpoint.json"
        endpoint.write_text(json.dumps({"origin": "https://untrusted.example"}))
        endpoint.chmod(0o600)
        with pytest.raises(ValueError, match="loopback"):
            reporter.request("/v1/reporting/handoff")
    finally:
        reporter.close()
