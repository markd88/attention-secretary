"""Host-managed delegation inside a registered goal; idle ticks never call the model."""
import asyncio

from secretary_host import make_host


def test_empty_tick_no_adapter_calls(case, store):
    host, model = make_host(case, store, activate=False)
    asyncio.run(host.tick())
    assert model.calls == []


def test_registered_goal_without_input_does_not_start_a_run(case, store):
    host, model = make_host(case, store)
    for _ in range(3):
        asyncio.run(host.tick())
    assert model.calls == []


def test_registered_worker_continues_its_validated_owned_session(case, store):
    from attention.contracts import RunContext
    host, model = make_host(case, store)
    async def scenario():
        with store.transaction() as connection:
            grant = connection.execute("SELECT grant_id FROM task_grants WHERE goal_id='g1'").fetchone()[0]
            connection.execute("INSERT INTO runs(run_id,goal_id,role,grant_id,fence,state,profile_id) VALUES ('parent','g1','main',?,1,'running','chosen-profile')", (grant,))
        context = RunContext(goal_id="g1",run_id="parent",actor_id="main",role="main",grant_id=grant,fence=1)
        first = await host._dispatch(context, "First worker run")
        await asyncio.gather(*list(host.supervisor.tasks.values()))
        await host._call_registered(context, first["worker_id"], "Continue same worker")
        await asyncio.gather(*list(host.supervisor.tasks.values()))
    asyncio.run(scenario())
    assert model.calls[-1].session_id == "owned-main-session"
    assert model.calls[-1].profile_id == "chosen-profile"


def test_worker_cannot_delegate_or_call_registered_agents(case, store):
    from attention.contracts import RunContext
    host, model = make_host(case, store)
    with store.transaction() as connection:
        grant = connection.execute("SELECT grant_id FROM task_grants WHERE goal_id='g1'").fetchone()[0]
        connection.execute("INSERT INTO runs(run_id,goal_id,role,worker_id,grant_id,fence,state) VALUES ('w-run','g1','worker','w1',?,1,'running')", (grant,))
    context = RunContext(goal_id="g1",run_id="w-run",actor_id="w1",role="worker",grant_id=grant,fence=1)
    for name, arguments in (("dispatch_worker", {"purpose": "Spawn"}),
                            ("call_registered_agent", {"agent_id": "w1", "purpose": "Continue"})):
        assert asyncio.run(host.dispatcher.call(context, name, arguments))["status"] == "denied"
    assert model.calls == []


def test_legacy_chief_tools_are_not_exposed(case, store):
    host, model = make_host(case, store, activate=False)
    for name in ("propose_goal", "plan_blocks", "propose_business_change", "verify_outcome"):
        assert name not in host.dispatcher.handlers
