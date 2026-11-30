"""A goal run reads owned artifacts through a bounded tool, not raw filesystem permission."""
import asyncio

from secretary_host import make_host
from test_authorization import setup_goal




def test_chief_reads_own_artifact_without_raw_file_permission(case,store):
    host,model = make_host(case,store,activate=False)
    # Register current main Run for an active goal; this is the real policy boundary.
    with store.transaction() as connection:
        connection.execute("UPDATE goal_contracts SET state='active' WHERE goal_id='g1'")
        grant = connection.execute("SELECT grant_id FROM task_grants WHERE goal_id='g1'").fetchone()[0]
        connection.execute("INSERT INTO runs(run_id,goal_id,role,grant_id,fence,state) VALUES ('reader','g1','main',?,1,'running')",(grant,))
    from attention.contracts import RunContext
    context = RunContext(goal_id='g1',run_id='reader',actor_id='main',role='main',grant_id=grant,fence=1)
    artifact = host.artifacts.save('g1','reader',b'a'*7000,'report',[])
    result = asyncio.run(host.dispatcher.call(context,'read_artifact',{'artifact_id':artifact.artifact_id}))
    assert result['status'] == 'ok'
    assert len(result['result']['body']) == 6000
    assert result['result']['next_offset'] == 6000
    last = asyncio.run(host.dispatcher.call(context,'read_artifact',{'artifact_id':artifact.artifact_id,'offset':6000}))
    assert last['result']['body'] == 'a'*1000
    assert last['result']['next_offset'] is None
    other = host.artifacts.save('g2','other',b'private other goal','report',[])
    import pytest
    with pytest.raises(PermissionError):
        asyncio.run(host.dispatcher.call(context,'read_artifact',{'artifact_id':other.artifact_id}))
    assert model.calls == []
