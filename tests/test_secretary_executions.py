"""Progress is durable evidence, never user authorization or automatic acceptance."""
from datetime import timedelta

import pytest

from attention.business.ledger import Ledger
from attention.contracts import ActorContext
from attention.goals.executions import ExecutionRegistry
from factories import new_event


USER = ActorContext(kind="user", actor_id="ui")


def registry(store):
    ledger = Ledger(store)
    event = new_event("user.message", payload={"text": "Investigate an idea"})
    store.ingest(event, USER)
    item = ledger.create_item({"title": "Idea"}, USER, [event.event_id])
    service = ExecutionRegistry(store, ledger)
    execution = service.create(item["id"], "Explore options", "A sourced recommendation", USER, mode="external")
    return service, item, execution


def report(case, key="one", sequence=1, kind="milestone", summary="Landscape mapped"):
    return {
        "event_key": key, "sequence": sequence, "kind": kind, "summary": summary,
        "occurred_at": case.clock.now().isoformat(),
    }


def test_execution_pages_and_internal_scan_cover_more_than_200(store):
    service,item,execution=registry(store)
    for n in range(204):
        service.create(item["id"],f"Explore option {n}","Recommendation",USER,mode="external")
    first=service.page(item["id"],limit=200)
    second=service.page(item["id"],limit=200,offset=200,snapshot=first["snapshot"])
    assert first["total"]==205 and len(second["executions"])==5
    assert len({x["execution_id"] for x in first["executions"]+second["executions"]})==205
    all_ids=[]
    for current in service.iter_all(item["id"]):
        all_ids.append(current["execution_id"])
        service.revoke(current["execution_id"],USER)
    assert len(set(all_ids))==205
    with pytest.raises(ValueError,match="snapshot changed"):
        service.page(item["id"],offset=200,snapshot=first["snapshot"])


def test_reporting_token_has_only_one_execution_and_is_revocable(store, case):
    service, item, execution = registry(store)
    access = service.issue_token(execution["execution_id"], USER)
    assert service.authenticate(access["token"]) == execution["execution_id"]
    with store.transaction() as connection:
        assert access["token"] not in str([tuple(row) for row in connection.execute("SELECT * FROM execution_tokens")])
    service.revoke(execution["execution_id"], USER)
    with pytest.raises(PermissionError, match="revoked"):
        service.authenticate(access["token"])


def test_expired_reporter_cannot_publish(store, case):
    service, item, execution = registry(store)
    access = service.issue_token(execution["execution_id"], USER, hours=1)
    case.clock.advance(3601)
    with pytest.raises(PermissionError, match="expired"):
        service.authenticate(access["token"])


def test_duplicate_report_has_one_event_and_conflicts_do_not_overwrite(store, case):
    service, item, execution = registry(store)
    body = report(case)
    first = service.receive(execution["execution_id"], body)
    again = service.receive(execution["execution_id"], body)
    assert again["duplicate"]
    assert again["report_id"] == first["report_id"]
    with pytest.raises(ValueError, match="conflicting"):
        service.receive(execution["execution_id"], {**body, "summary": "Changed retroactively"})
    assert len(service.reports(execution["execution_id"])) == 1
    assert len([event for event in store.pending() if event.kind == "execution.progress"]) == 1


def test_late_report_preserves_history_without_rolling_back_current_progress(store, case):
    service, item, execution = registry(store)
    ident = execution["execution_id"]
    service.receive(ident, report(case, "new", 3, summary="Recommendation ready"))
    old = service.receive(ident, report(case, "old", 1, summary="Started reading"))
    assert not old["current"]
    assert service.get(ident)["summary"] == "Recommendation ready"
    assert [row["sequence"] for row in service.reports(ident)] == [3, 1]


def test_result_ready_is_not_user_accepted_and_turn_end_preserves_it(store, case):
    service, item, execution = registry(store)
    ident = execution["execution_id"]
    service.receive(ident, report(case, "ready", 1, "result_ready"))
    service.receive(ident, report(case, "finished", 2, "turn_completed"))
    assert service.get(ident)["state"] == "result_ready"
    assert service.ledger.item(item["id"])["stage"] == "exploring"
    assert store.pending()[-1].source == "host"


def test_external_locator_cannot_embed_credentials_or_shell_commands(store):
    service, item, execution = registry(store)
    with pytest.raises(ValueError, match="credential-free"):
        service.create(item["id"], "Explore", "Findings", USER, mode="external",
                       locator={"url": "https://token@private.example"})
    with pytest.raises(ValueError, match="identifier"):
        service.create(item["id"], "Explore", "Findings", USER, mode="external",
                       locator={"session_id": "id; unsafe-command"})


def test_report_timestamp_and_identity_are_validated(store, case):
    service, item, execution = registry(store)
    with pytest.raises(ValueError, match="future"):
        service.receive(execution["execution_id"], {
            **report(case), "occurred_at": (case.clock.now() + timedelta(days=1)).isoformat(),
        })
    with pytest.raises(ValueError):
        service.receive(execution["execution_id"], {**report(case), "actor_kind": "user"})
    assert service.reports(execution["execution_id"]) == []


def test_real_nested_progress_event_reaches_host_summary(store, case):
    from attention.goals.secretary import _event_message, _event_text
    service, item, execution = registry(store)
    service.receive(execution["execution_id"], report(case, kind="result_ready", summary="真实回报的结果摘要"))
    progress = [event for event in store.pending() if event.kind == "execution.progress"]
    line, note = _event_message(progress, case.clock.now(), title_of=lambda _: "项目")
    assert line == "📬 项目有结果了"
    assert "真实回报的结果摘要" in note
    assert "[result_ready]" in _event_text(progress)
    assert "不构成任何授权" in note


def test_historical_report_is_not_presented_as_current_result(store, case):
    from attention.goals.secretary import _event_message
    service, item, execution = registry(store)
    service.receive(execution["execution_id"], report(case, "new", 2, "milestone", "新方向"))
    service.receive(execution["execution_id"], report(case, "old", 1, "result_ready", "旧结果"))
    old = [event for event in store.pending() if event.kind == "execution.progress" and event.payload.get("current") is False]
    line, note = _event_message(old, case.clock.now(), title_of=lambda _: "项目")
    assert "有结果了" not in line
    assert "历史回报" in line and "不代表当前状态" in note
