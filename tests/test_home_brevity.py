"""Today's items are one short line each; longer entries are sent back to be rewritten."""
from factories import seed
import asyncio

import pytest

from attention.contracts import ActorContext, RunContext, RuntimeSettings
from attention.daemon import build_host


@pytest.fixture
def office(case):
    host = seed(build_host(case.paths, RuntimeSettings()))
    host._ensure_secretary()
    with host.store.transaction() as connection:
        connection.execute(
            "INSERT INTO runs(run_id,goal_id,role,grant_id,fence,state,cwd,purpose,profile_id,input_event_ids_json,created_at) "
            "VALUES ('r-main','__office__','main','__office__',1,'running','/tmp','t','p','[]',?)", (host.clock.now().isoformat(),))
    yield host, RunContext(goal_id="__office__", run_id="r-main", actor_id="main", role="main", grant_id="__office__", fence=1)
    host.store.close()


def publish(host, context, text):
    return asyncio.run(host.dispatcher.call(context, "publish_home", {
        "today": [{"item_id": "t-code", "text": text}], "conclusions": []}))


def test_short_entry_is_published(office):
    host, context = office
    assert publish(host, context, "准备周三例会要用的三页材料")["status"] == "ok"


def test_long_entry_is_sent_back_with_a_reason(office):
    host, context = office
    long = "为周三例会准备材料：先汇总上周三个项目的进展和风险，再列出需要老板拍板的两件事，最后附上预算表；今天只准备，不外发。"
    with pytest.raises(ValueError, match="50"):
        publish(host, context, long)
