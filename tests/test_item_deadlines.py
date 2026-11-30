"""The secretary may add inferred deadlines (with a stated reason) but never overrides ones the user confirmed."""
from factories import seed
import pytest

from attention.contracts import ActorContext, RuntimeSettings
from attention.daemon import build_host
from attention.runtime.inbox import Inbox

USER = ActorContext(kind="user", actor_id="ui")
INFERRED = {"kind": "fixed", "on": "2026-12-04", "strength": "inferred", "rule": "标题写“发布前”，按 12/4 发布日推断"}


@pytest.fixture
def office(case):
    host = seed(build_host(case.paths, RuntimeSettings()))
    host._ensure_secretary()
    with host.store.transaction() as connection:
        connection.execute(
            "INSERT INTO runs(run_id,goal_id,role,grant_id,fence,state,cwd,purpose,profile_id,input_event_ids_json,created_at) "
            "VALUES ('r-main','__office__','main','__office__',1,'running','/tmp','t','p','[]',?)", (host.clock.now().isoformat(),))
    ref = Inbox(host.store).receive_user_message("deadline context", USER)
    yield host, ActorContext(kind="main", actor_id="main", run_id="r-main"), ref
    host.store.close()


def update(host, actor, ref, item_id, deadline):
    item = host.ledger.item(item_id)
    return host.ledger.update_item(item_id, {"deadline": deadline}, item["revision"], actor, [ref])


def test_secretary_adds_an_inferred_deadline(office):
    host, secretary, ref = office
    item = update(host, secretary, ref, "t-code", INFERRED)
    assert item["deadline"] == INFERRED


def test_secretary_cannot_claim_a_hard_deadline(office):
    host, secretary, ref = office
    with pytest.raises(PermissionError):
        update(host, secretary, ref, "t-code", {**INFERRED, "strength": "hard"})


def test_secretary_cannot_override_a_confirmed_deadline(office):
    host, secretary, ref = office
    assert host.ledger.item("t-research")["deadline"]["strength"] == "hard"
    with pytest.raises(PermissionError):
        update(host, secretary, ref, "t-research", INFERRED)


def test_user_can_set_or_change_any_deadline(office):
    host, secretary, ref = office
    item = update(host, USER, ref, "t-research", {"kind": "fixed", "on": "2026-12-10", "strength": "hard"})
    assert item["deadline"]["on"] == "2026-12-10"


@pytest.mark.parametrize("bad", [{"kind": "fixed", "on": "12/4", "strength": "inferred", "rule": "x"},
                                 {"kind": "fixed", "on": "2026-12-04", "strength": "inferred"},
                                 {"kind": "someday", "strength": "inferred", "rule": "x"}])
def test_invalid_deadlines_are_refused(office, bad):
    host, secretary, ref = office
    with pytest.raises(ValueError):
        update(host, secretary, ref, "t-code", bad)


def test_secretary_cannot_create_an_item_with_a_hard_deadline(office):
    host, secretary, ref = office
    with pytest.raises(PermissionError):
        host.ledger.create_item({"title": "New", "deadline": {**INFERRED, "strength": "hard"}}, secretary, [ref])
    assert host.ledger.create_item({"title": "New", "deadline": INFERRED}, secretary, [ref])["deadline"] == INFERRED
