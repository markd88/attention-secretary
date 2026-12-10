"""The secretary's own initiative: first-round research of items not started yet, inside Host-enforced limits.
Work the user asks for (citing their message as requested_by) is outside those limits. Over capacity, research
queues; a delivered result waits for the user; the moment the user steps in, the item is theirs."""
import asyncio
from types import SimpleNamespace

import pytest

from attention.agents.terminals import SECRETARY
from attention.runtime.inbox import Inbox
from test_secretary_terminal import (FAKE_CLAUDE, USER, office, ready_item, screen, secretary_context, tick,  # noqa: F401
                                     wait_for)


def call(host, name, **arguments):
    """As the secretary sees it: a refusal comes back as an error with its reason."""
    try:
        return asyncio.run(host.dispatcher.call(secretary_context(host), name, arguments))
    except (PermissionError, ValueError) as error:
        return {"status": "error", "reason": str(error)}


def offered_long_ago(host, item_id, hours=25):
    from datetime import timedelta
    from attention.goals.initiative import OFFER_PREFIX
    from attention.runtime.store import encode
    with host.store.transaction() as connection:
        connection.execute("INSERT INTO settings(key,value_json) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                           (OFFER_PREFIX + item_id, encode({"at": (host.clock.now() - timedelta(hours=hours)).isoformat()})))


def research(host, item_id, offered=True, **extra):
    if offered and "requested_by" not in extra and host.initiatives.offered_at(item_id) is None:
        offered_long_ago(host, item_id)   # the user left the offer unanswered for a day
    return call(host, "create_execution", item_id=item_id, objective="Look into CPT", expected_outcome="A research brief", **extra)


def said(host, text="去调研一下"):
    return Inbox(host.store).receive_user_message(text, USER)


def new_item(host, title, **fields):
    return host.ledger.create_item({"title": title, **fields}, USER, [said(host, title)])


def report(host, execution_id, kind="result_ready"):
    execution = host.executions.get(execution_id)
    context = SimpleNamespace(goal_id=execution_id, role="worker", actor_id=execution["worker_id"], run_id="r-" + kind)
    return host._report_progress(context, kind, "Three directions found", "done-" + kind)


def test_own_initiative_starts_research_with_the_fixed_note(office):
    host, clock = office
    item = ready_item(host)
    result = research(host, item["id"])
    assert result["status"] == "ok", result
    ident = result["result"]["execution"]["execution_id"]
    assert result["result"]["initiative"] == "pre_research"
    assert host.executions.get(ident)["capabilities"]["initiative"] == "pre_research"
    assert wait_for(lambda: "预先调研" in screen(host, ident) or host.terminals.get(ident).queue == [], host)
    assert host.initiatives.view(item["id"])["state"] == "running"


@pytest.mark.parametrize("change", ["project", "completed", "capture_only", "session", "claimed"])
def test_own_initiative_is_refused_outside_its_limits(office, tmp_path, change):
    host, clock = office
    item = ready_item(host)
    if change == "project":
        folder = tmp_path / "repo"; folder.mkdir()
        host.ledger.update_item(item["id"], {"project_dir": str(folder)}, item["revision"], USER, [said(host)])
    elif change == "completed":
        host.ledger.update_item(item["id"], {"stage": "completed"}, item["revision"], USER, [said(host, "这个做完了")])
    elif change == "capture_only":
        host.ledger.update_item(item["id"], {"capture_only": True}, item["revision"], USER, [said(host)])
    elif change == "session":
        assert research(host, item["id"], requested_by=said(host))["status"] == "ok"
    else:
        host.initiatives.claim(item["id"], "declined")
    result = research(host, item["id"])
    assert result["status"] != "ok" and "requested_by" in str(result), result


def test_the_users_word_opens_work_the_secretary_may_not_start_itself(office, tmp_path):
    host, clock = office
    item = ready_item(host)
    folder = tmp_path / "repo"; folder.mkdir()
    host.ledger.update_item(item["id"], {"project_dir": str(folder)}, item["revision"], USER, [said(host)])
    assert research(host, item["id"])["status"] != "ok"
    assert research(host, item["id"], requested_by="not-a-message")["status"] != "ok"
    result = research(host, item["id"], requested_by=said(host, "开始做吧"))
    assert result["status"] == "ok", result
    assert "initiative" not in host.executions.get(result["result"]["execution"]["execution_id"])["capabilities"]


def test_over_capacity_research_queues_in_order_and_starts_when_a_slot_frees(office):
    host, clock = office
    host.supervisor.quota.settings = host.supervisor.quota.settings.model_copy(update={"worker_limit": 1})
    first = ready_item(host)
    second, third = new_item(host, "Second"), new_item(host, "Third")
    one = research(host, first["id"])["result"]["execution"]["execution_id"]
    queued = research(host, second["id"])["result"]
    assert queued["queued"] is True and queued["position"] == 1
    assert research(host, third["id"])["result"]["position"] == 2
    assert host.initiatives.view(third["id"]) == {"state": "queued", "position": 2,
                                                 "execution_id": host.initiatives.queue()[1]["execution_id"]}
    assert research(host, second["id"])["status"] != "ok"          # already queued: no second place in line
    tick(host)
    assert [e["item_id"] for e in host.initiatives.queue()] == [second["id"], third["id"]]   # still full
    assert wait_for(lambda: host.terminals.get(one).idle, host)
    report(host, one)                                                  # delivered: its slot is given back
    assert wait_for(lambda: host.terminals.get(one) is None, host, 15)
    tick(host)
    assert [e["item_id"] for e in host.initiatives.queue()] == [third["id"]]
    assert host.initiatives.view(second["id"])["state"] == "running"


def test_queue_survives_a_restart_and_drops_what_no_longer_qualifies(office, tmp_path):
    host, clock = office
    host.supervisor.quota.settings = host.supervisor.quota.settings.model_copy(update={"worker_limit": 1})
    first = ready_item(host)
    waiting = new_item(host, "Waiting")
    research(host, first["id"])
    assert research(host, waiting["id"])["result"]["queued"]
    from attention.goals.initiative import Initiatives
    assert [e["item_id"] for e in Initiatives(host).queue()] == [waiting["id"]]   # read from the database, not memory
    folder = tmp_path / "repo"; folder.mkdir()
    current = host.ledger.item(waiting["id"])
    host.ledger.update_item(waiting["id"], {"project_dir": str(folder)}, current["revision"], USER, [said(host)])
    host.terminals.stop(host._task_session(first["id"])["execution_id"])
    assert wait_for(lambda: host.initiatives.has_room(), host, 15)
    asyncio.run(host.initiatives.start_queued())
    assert host.initiatives.queue() == [] and host.initiatives.view(waiting["id"]) is None
    events = [e for e in host.store.pending("__office__") if e.kind == "initiative.update"]
    assert events and events[-1].payload["what"] == "withdrawn" and "project folder" in events[-1].payload["reason"]


def test_a_delivered_result_waits_for_the_user(office):
    host, clock = office
    item = ready_item(host)
    ident = research(host, item["id"])["result"]["execution"]["execution_id"]
    assert call(host, "continue_execution", execution_id=ident, purpose="Also check prices")["status"] == "ok"
    assert call(host, "continue_execution", execution_id=ident, purpose="And more")["status"] != "ok"   # one nudge only
    report(host, ident)
    assert host.ledger.item(item["id"])["stage"] == "result_ready"
    assert host.terminals.get(ident).pending_close
    assert host.initiatives.view(item["id"]) is None
    refused = call(host, "continue_execution", execution_id=ident, purpose="Go deeper")
    assert refused["status"] != "ok" and "requested_by" in str(refused)
    assert call(host, "continue_execution", execution_id=ident, purpose="Go deeper",
                requested_by=said(host, "深挖第二个方向"))["status"] == "ok"


def test_looking_is_not_taking_over_but_typing_is(office):
    host, clock = office
    item = ready_item(host)
    ident = research(host, item["id"])["result"]["execution"]["execution_id"]
    assert wait_for(lambda: host.terminals.get(ident).idle, host)
    host.terminals.read(ident, 0)                                      # the user opens the tab and reads
    assert host.initiatives.claimed(item["id"]) is None
    host.terminals.write(USER, ident, "换个方向，看看开源实现\r".encode())
    assert wait_for(lambda: host.initiatives.claimed(item["id"]) == "taken_over", host)
    assert host.initiatives.view(item["id"]) is None
    report(host, ident)
    assert not host.terminals.get(ident).user_engaged or wait_for(lambda: host.terminals.get(ident) is not None, host, 1)
    assert research(host, new_item(host, "Other")["id"])["status"] == "ok"      # other items unaffected
    assert call(host, "continue_execution", execution_id=ident, purpose="more")["status"] != "ok"


def test_the_user_can_take_over_or_decline_queued_research(office):
    host, clock = office
    host.supervisor.quota.settings = host.supervisor.quota.settings.model_copy(update={"worker_limit": 1})
    research(host, ready_item(host)["id"])
    mine, skip = new_item(host, "Mine"), new_item(host, "Skip")
    research(host, mine["id"]); research(host, skip["id"])
    ident = asyncio.run(host.initiatives.take_over(mine["id"]))           # 我来接手: starts now, as the user's
    assert host.terminals.get(ident) is not None and host.terminals.get(ident).user_engaged
    assert host.initiatives.claimed(mine["id"]) == "taken_over"
    host.initiatives.decline(skip["id"])                                    # 不用调研
    assert host.initiatives.queue() == [] and host.initiatives.claimed(skip["id"]) == "declined"
    tick(host)
    assert research(host, skip["id"])["status"] != "ok"                    # not picked up again on its own
    assert research(host, skip["id"], requested_by=said(host, "还是调研一下吧"))["status"] == "ok"


def test_stopping_running_research_or_closing_its_tab_declines_it(office):
    host, clock = office
    item, other = ready_item(host), None
    ident = research(host, item["id"])["result"]["execution"]["execution_id"]
    host.terminals.close(USER, ident)                                       # the tab's ×
    assert host.initiatives.claimed(item["id"]) == "declined"
    other = new_item(host, "Other")
    research(host, other["id"])
    host.initiatives.decline(other["id"])                                   # 停下
    assert host.initiatives.claimed(other["id"]) == "declined"
    third = new_item(host, "Third")
    third_id = research(host, third["id"])["result"]["execution"]["execution_id"]
    assert call(host, "close_execution", execution_id=third_id)["result"]["declined"]   # the user told the secretary
    assert research(host, third["id"])["status"] != "ok"


def test_the_secretary_is_told_its_initiative_and_the_requested_by_rule():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "src/attention/resources"
    dispatch = (root / "plugins/attention/skills/attention-dispatch/SKILL.md").read_text()
    assert "requested_by" in dispatch


def test_the_secretary_offers_a_first_step_instead_of_starting_it_silently():
    """Decided 2026-12-10: when an executor could do an item's first step (research, lists, drafts, or a session for
    code), the secretary asks: in the new item's draft, and collected into one question on a routine check. Only the
    user's yes starts it, cited as requested_by; nothing starts on the secretary's own initiative."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "src/attention/resources"
    dispatch = (root / "plugins/attention/skills/attention-dispatch/SKILL.md").read_text()
    intake = (root / "plugins/attention/skills/attention-intake/SKILL.md").read_text()
    rules = (root / "secretary.md").read_text()
    assert "Offering to do the first step" in dispatch
    for kind in ("research", "list", "draft", "去推进"):
        assert kind in dispatch, kind
    assert "without asking first" in dispatch and "offer_first_step" in dispatch and "24 hours" in dispatch
    assert "research only" in dispatch and "decline_first_step" in dispatch
    assert "**先做第一步**" in intake and "requested_by" in intake
    assert "you may start it right away" not in intake
    assert "Offering to do the first step" in rules and "and start it;" not in rules


def test_the_window_sees_the_initiative_and_the_tasks_workspace(office):
    from attention.task_workspace import execution_entry
    host, clock = office
    host.supervisor.quota.settings = host.supervisor.quota.settings.model_copy(update={"worker_limit": 1})
    first, second = ready_item(host), None
    ident = research(host, first["id"])["result"]["execution"]["execution_id"]
    second = new_item(host, "Second")
    research(host, second["id"])
    running, queued = execution_entry(host, first["id"]), execution_entry(host, second["id"])
    assert running["initiative"]["state"] == "running" and running["initiative"]["execution_id"] == ident
    assert running["workspace"].endswith("/workspaces/executions/" + ident)
    assert queued["initiative"]["state"] == "queued" and queued["initiative"]["position"] == 1
    assert queued["workspace"] is None                                   # nothing on disk until it starts
    host.initiatives.decline(second["id"])
    assert execution_entry(host, second["id"])["initiative"] is None


@pytest.mark.parametrize("ending", ["completed", "deleted"])
def test_research_delivering_after_the_item_ended_leaves_it_ended(office, ending):
    """Review 2026-12-08: a result arriving after the user finished or deleted the item must not reopen it."""
    host, clock = office
    item = ready_item(host)
    ident = research(host, item["id"])["result"]["execution"]["execution_id"]
    current = host.ledger.item(item["id"])
    if ending == "completed":
        host.ledger.update_item(item["id"], {"stage": "completed"}, current["revision"], USER, [said(host, "做完了")])
    else:
        from attention.business.deletion import delete_item
        delete_item(host, item["id"], current["revision"], USER)
    before = host.ledger.item(item["id"])
    host.initiatives.on_result(host.executions.get(ident))
    after = host.ledger.item(item["id"])
    assert after["stage"] == before["stage"] and after["revision"] == before["revision"]
    with host.store.transaction() as connection:
        found = connection.execute("SELECT COUNT(*) FROM business_search WHERE id=?", (item["id"],)).fetchone()[0]
    assert found == (0 if ending == "deleted" else 1)


def test_executor_starts_are_logged_with_who_asked(office):
    import json as _json
    host, clock = office
    item = ready_item(host)
    assert research(host, item["id"])["status"] == "ok"
    log = host.events.folder / "events.log"
    events = [_json.loads(line) for line in log.read_text().splitlines()]
    assert any(e["event"] == "execution_request" and e["asked"] == "initiative" and e["item"] == item["id"] for e in events)
    assert any(e["event"] == "execution_start" and e["item"] == item["id"] for e in events)
    assert item["title"] not in log.read_text()


def test_own_research_needs_an_offer_left_unanswered_for_a_day(office):
    """Decided 2026-12-10: offer first; start on your own only after 24 hours without an answer, research only."""
    host, clock = office
    item = ready_item(host)
    refused = research(host, item["id"], offered=False)
    assert refused["status"] != "ok" and "offer_first_step" in str(refused)
    assert call(host, "offer_first_step", item_id=item["id"])["status"] == "ok"
    first = host.initiatives.offered_at(item["id"])
    assert "24 hours" in str(research(host, item["id"], offered=False))
    from datetime import timedelta
    clock.offset += timedelta(hours=23)
    call(host, "offer_first_step", item_id=item["id"])                # offering again keeps the first time
    assert host.initiatives.offered_at(item["id"]) == first
    assert host.initiatives.due_offers() == []
    clock.offset += timedelta(hours=1, minutes=1)
    assert host.initiatives.due_offers() == [item["id"]]
    assert research(host, item["id"], offered=False)["status"] == "ok"
    assert host.initiatives.due_offers() == []                        # it has a session now


def test_the_users_no_to_an_offer_stops_it_for_good(office):
    host, clock = office
    item = ready_item(host)
    call(host, "offer_first_step", item_id=item["id"])
    assert call(host, "decline_first_step", item_id=item["id"], said_by="made-up")["status"] != "ok"
    no = said(host, "不用查")
    assert call(host, "decline_first_step", item_id=item["id"], said_by=no)["status"] == "ok"
    offered_long_ago(host, item["id"])
    assert host.initiatives.due_offers() == []
    assert research(host, item["id"])["status"] != "ok"
    assert research(host, item["id"], requested_by=said(host, "还是查一下吧"))["status"] == "ok"


def test_a_routine_check_names_offers_left_unanswered_for_a_day(office):
    from attention.contracts import ActorContext, RuntimeEvent
    from attention.goals.secretary import PERIODIC_PURPOSE
    host, clock = office
    tick(host)
    assert wait_for(lambda: "READY" in screen(host), host)
    terminal = host.terminals.get(SECRETARY)
    terminal.idle = terminal.prompted = True
    terminal.last_user_input = 0
    item = ready_item(host)
    offered_long_ago(host, item["id"])
    event = RuntimeEvent(event_id="check-offers", source="timer", source_key="check-offers", kind="timer.due",
                         goal_id="__office__", payload={"purpose": PERIODIC_PURPOSE}, created_at=clock.now())
    host.store.ingest(event, ActorContext(kind="host", actor_id="scheduler"))
    notes = []
    async def capture(key, line, ids, note): notes.append(note)
    host.terminals.inject = capture
    asyncio.run(host._deliver_to_terminal([event]))
    assert "超过 24 小时" in notes[0] and item["id"] in notes[0] and "不带 requested_by" in notes[0]
