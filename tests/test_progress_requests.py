"""Bound progress request/reply and task status; no real inference."""
import asyncio
from datetime import timedelta
import json
from types import SimpleNamespace
import pytest
from attention.contracts import ActorContext,RunContext,RuntimeSettings
from attention.daemon import build_host
from attention.runtime.inbox import Inbox

USER=ActorContext(kind='user',actor_id='ui')


def fixture(case):
    host=build_host(case.paths,RuntimeSettings());host.clock=host.store.clock=case.clock
    host._ensure_secretary()
    ref=Inbox(host.store).receive_user_message('Work',USER);item=host.ledger.create_item({'title':'Work','stage':'in_progress'},USER,[ref])
    execution=host.executions.create(item['id'],'Work','Result',USER,mode='managed');ident=execution['execution_id']
    from attention.runtime.store import encode
    from attention.goals.secretary import EXECUTION_ACTIONS
    with host.store.transaction() as db:
        db.execute("INSERT INTO runs(run_id,goal_id,role,grant_id,fence,state,profile_id,cwd) VALUES ('sec-run','__office__','main','__office__',1,'running','fixture','/tmp')")
        db.execute("INSERT INTO task_pools VALUES (? ,?,'user','date','active')",(ident,encode({'actions':sorted(EXECUTION_ACTIONS)})))
        db.execute("INSERT INTO goal_contracts(goal_id,task_id,contract_json,state,fence,created_at) VALUES (?,?,'{}','active',1,'date')",(ident,item['id']))
        db.execute("INSERT INTO task_grants(grant_id,goal_id,pool_id,fence,scope_json,issued_by,issued_at) VALUES (?,?,?,1,?,'user','date')",(ident,ident,ident,encode({'actions':sorted(EXECUTION_ACTIONS)})))
        db.execute("INSERT INTO runs(run_id,goal_id,role,worker_id,grant_id,fence,state,profile_id,cwd) VALUES ('worker-run',?,'worker',?,?,1,'running','fixture','/tmp')",(ident,ident,ident))
        db.execute("UPDATE executions SET worker_id=?,goal_id=? WHERE execution_id=?",(ident,ident,ident))
    sec=RunContext(goal_id='__office__',run_id='sec-run',actor_id='main',role='main',grant_id='__office__',fence=1)
    worker=RunContext(goal_id=ident,run_id='worker-run',actor_id=ident,role='worker',grant_id=ident,fence=1)
    terminal=SimpleNamespace(key=ident,run_id='worker-run',request=SimpleNamespace(fence=1),queue=[],inflight=[],awaiting_submit=False,alive=lambda:True)
    host.terminals.terminals[ident]=terminal;host.terminals.get=lambda key:host.terminals.terminals.get(key)
    host.terminals.can_inject=lambda key:True
    return host,item,ident,sec,worker,terminal


def test_concurrent_delivery_and_stop_during_injection_do_not_revive_request(case):
    host,item,ident,sec,worker,terminal=fixture(case)
    req=host.progress_requests.ask(sec,ident,'Progress?','stop-race')
    calls=[]
    async def scenario():
        entered=asyncio.Event();release=asyncio.Event()
        async def inject(key,line,note, **more):calls.append(key);entered.set();await release.wait()
        host.terminals.inject=inject
        first=asyncio.create_task(host.progress_requests.deliver())
        await entered.wait()
        await host.progress_requests.deliver()
        assert calls==[ident]
        host.executions.revoke(ident,USER)
        release.set();await first
    try:
        asyncio.run(scenario())
        assert host.progress_requests.list(ident)[0]['state']=='cancelled'
        with pytest.raises((PermissionError,ValueError)):host.progress_requests.reply(worker,req['request_id'],'milestone','Late')
    finally:host.terminals.terminals.clear();host.store.close()


def test_generation_change_while_awaiting_injection_is_unconfirmed(case):
    host,item,ident,sec,worker,terminal=fixture(case)
    req=host.progress_requests.ask(sec,ident,'Progress?','generation-race')
    async def inject(key,line,note, **more):terminal.run_id='new-generation'
    host.terminals.inject=inject
    try:
        asyncio.run(host.progress_requests.deliver())
        assert host.progress_requests.list(ident)[0]['state']=='unconfirmed'
    finally:host.terminals.terminals.clear();host.store.close()


def test_outstanding_and_rate_checks_are_not_truncated_by_recent_list(case):
    host,item,ident,sec,worker,terminal=fixture(case)
    req=host.progress_requests.ask(sec,ident,'Progress?','older-outstanding')
    try:
        with host.store.transaction() as db:
            for n in range(25):
                fake={**req,'request_id':'fake-'+str(n),'request_key':'fake-'+str(n),'state':'replied','created_at':(case.clock.now()-timedelta(days=2)).isoformat()}
                db.execute('INSERT INTO settings VALUES (?,?)',('progress_request:'+fake['request_id'],json.dumps(fake)))
        assert all(x['request_id']!=req['request_id'] for x in host.progress_requests.list(ident))
        assert host.progress_requests.ask(sec,ident,'Another?','another')['status']=='already_pending'
    finally:host.terminals.terminals.clear();host.store.close()


def test_pending_scan_has_no_first_page_starvation(case):
    host,item,ident,sec,worker,terminal=fixture(case)
    req=host.progress_requests.ask(sec,ident,'Progress?','pending-scan')
    try:
        with host.store.transaction() as db:
            for n in range(205):
                fake={**req,'request_id':'pending-'+str(n),'request_key':'pending-'+str(n)}
                db.execute('INSERT INTO settings VALUES (?,?)',('progress_request:'+fake['request_id'],json.dumps(fake)))
        assert len(list(host.progress_requests._pending()))==206
    finally:host.terminals.terminals.clear();host.store.close()


def test_progress_request_reply_sync_is_bound_deduped_and_never_completes(case):
    host,item,ident,sec,worker,terminal=fixture(case)
    calls=[]
    async def inject(key,line,note, **more):calls.append((key,line,note))
    host.terminals.inject=inject
    try:
        req=host.progress_requests.ask(sec,ident,'Where are you?','check-1')
        assert host.progress_requests.ask(sec,ident,'Where are you?','check-1')['request_id']==req['request_id']
        terminal.queue=['user input'];asyncio.run(host.progress_requests.deliver());assert calls==[]
        terminal.queue=[];asyncio.run(host.progress_requests.deliver());assert len(calls)==1 and req['request_id'] in calls[0][2]
        result=host.progress_requests.reply(worker,req['request_id'],'result_ready','Draft ready','Review draft')
        assert host.progress_requests.reply(worker,req['request_id'],'result_ready','Draft ready','Review draft')['duplicate']
        synced=host.progress_requests.sync_status(sec,ident,result['report_id'])
        assert synced['item']['stage']=='result_ready' and synced['item']['summary']=='Draft ready'
        assert host.progress_requests.sync_status(sec,ident,result['report_id'])['duplicate']
        assert host.ledger.item(item['id'])['stage']!='completed'
        assert host.progress_requests.ask(sec,ident,'Again','check-2')['status']=='recent_report'
    finally:host.terminals.terminals.clear();host.store.close()


def test_fast_reply_during_injection_is_not_overwritten(case):
    host,item,ident,sec,worker,terminal=fixture(case)
    req=host.progress_requests.ask(sec,ident,'Progress?','fast')
    async def inject(key,line,note, **more):host.progress_requests.reply(worker,req['request_id'],'milestone','Halfway')
    host.terminals.inject=inject
    try:
        asyncio.run(host.progress_requests.deliver())
        assert host.progress_requests.list(ident)[0]['state']=='replied'
    finally:host.terminals.terminals.clear();host.store.close()


def test_status_sync_rejects_user_change_after_report(case):
    host,item,ident,sec,worker,terminal=fixture(case)
    try:
        report=host._report_progress(worker,'milestone','Halfway','report')
        case.clock.advance(10)
        ref=Inbox(host.store).receive_user_message('Changed goal',USER)
        current=host.ledger.item(item['id'])
        host.ledger.update_item(item['id'],{'next_action':'New instruction'},current['revision'],USER,[ref])
        with pytest.raises(ValueError,match='changed after'):host.progress_requests.sync_status(sec,ident,report['report_id'])
    finally:host.terminals.terminals.clear();host.store.close()


def test_request_crash_timeout_and_wrong_generation_do_not_replay(case):
    host,item,ident,sec,worker,terminal=fixture(case);calls=[]
    async def inject(key,line,note, **more):calls.append(line);raise OSError('response lost')
    host.terminals.inject=inject
    try:
        req=host.progress_requests.ask(sec,ident,'Progress?','check-1')
        asyncio.run(host.progress_requests.deliver());asyncio.run(host.progress_requests.deliver())
        assert len(calls)==1 and host.progress_requests.list(ident)[0]['state']=='unconfirmed'
        with pytest.raises(PermissionError):host.progress_requests.reply(worker.model_copy(update={'fence':2}),req['request_id'],'milestone','Wrong')
        with pytest.raises(ValueError):host.progress_requests.reply(worker,req['request_id'],'milestone','Not confirmed')
    finally:host.terminals.terminals.clear();host.store.close()
