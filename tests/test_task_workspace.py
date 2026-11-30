"""Workspace choices never start tasks; task opening resolves the right session."""
from pathlib import Path
import pytest
from attention.daemon import build_host
from attention.contracts import RuntimeSettings,ActorContext
from attention.runtime.inbox import Inbox
from attention.task_workspace import WorkspaceChoice,select_workspace,execution_entry

USER=ActorContext(kind='user',actor_id='ui')


def test_task_workspace_picker_stale_callback_does_not_change_new_form():
    import subprocess
    root=Path(__file__).resolve().parents[1]
    subprocess.run(['node',str(root/'tests/js/task_workspace_picker.js'),str(root/'src/attention/resources/web/secretary.js')],check=True,capture_output=True,text=True,timeout=10)


def test_task_quick_entry_real_ui_renderer():
    import subprocess
    root=Path(__file__).resolve().parents[1]
    subprocess.run(['node',str(root/'tests/js/task_quick_entry.js'),str(root/'src/attention/resources/web/secretary.js')],check=True,capture_output=True,text=True,timeout=10)


def test_four_workspace_choices_persist_without_execution(case,tmp_path):
    host=build_host(case.paths,RuntimeSettings())
    ref=Inbox(host.store).receive_user_message('Synthetic task',USER)
    item=host.ledger.create_item({'title':'task'},USER,[ref])
    folder=tmp_path/'new-task'
    try:
        for choice,path in [('new',str(folder)),('existing',str(folder)),('none',None),('undecided',None)]:
            item=select_workspace(host,item['id'],WorkspaceChoice(choice=choice,path=path,expected_revision=item['revision']),USER)
            assert item['workspace_choice']==choice and item['project_dir']==path
        assert folder.is_dir() and host.executions.list(item['id'])==[]
        assert execution_entry(host,item['id'])['state']=='none'
        with pytest.raises(ValueError):select_workspace(host,item['id'],WorkspaceChoice(choice='new',path=str(tmp_path/'should-not-create'),expected_revision=1),USER)
        assert not (tmp_path/'should-not-create').exists()
    finally:host.store.close()


def test_workspace_rejects_private_paths_and_live_execution(case,tmp_path):
    host=build_host(case.paths,RuntimeSettings())
    ref=Inbox(host.store).receive_user_message('Synthetic',USER);item=host.ledger.create_item({'title':'task'},USER,[ref])
    try:
        for path in (str(Path.home()),str(host.artifacts.paths.root_dir/'private-task')):
            with pytest.raises(ValueError):select_workspace(host,item['id'],WorkspaceChoice(choice='new',path=path,expected_revision=item['revision']),USER)
        first=host.executions.create(item['id'],'Work','Result',USER,mode='managed')
        # A running session no longer blocks the change: the task's next session opens in the new folder.
        moved=select_workspace(host,item['id'],WorkspaceChoice(choice='existing',path=str(tmp_path),expected_revision=item['revision']),USER)
        assert moved['project_dir']==str(tmp_path.resolve())
        assert execution_entry(host,item['id'])['entries'][0]['execution_id']==first['execution_id']
        host.executions.create(item['id'],'Other work','Result',USER,mode='external')
        assert execution_entry(host,item['id'])['state']=='choose'
    finally:host.store.close()


def test_workspace_and_discussion_api_require_user_origin(case,tmp_path):
    from fastapi.testclient import TestClient
    from attention.api.routes import create_app
    host=build_host(case.paths,RuntimeSettings());app=create_app(host,case.paths,RuntimeSettings());origin='http://127.0.0.1:8765';app.state.auth.bind_origin(origin)
    headers={'Authorization':'Bearer '+app.state.auth.ui_token,'Origin':origin}
    ref=Inbox(host.store).receive_user_message('Synthetic',USER);item=host.ledger.create_item({'title':'Task context'},USER,[ref])
    route=f"/v1/items/{item['id']}"
    try:
        with TestClient(app,base_url=origin) as client:
            body={'choice':'none','path':None,'expected_revision':item['revision']}
            assert client.post(route+'/workspace',json=body).status_code==401
            assert client.post(route+'/workspace',headers=headers,json=body).status_code==200
            assert client.get(route,headers=headers).json()['item']['workspace_choice']=='none'
            assert client.post(route+'/discuss',headers=headers,json={}).status_code==200
            events=[e for e in host.store.pending() if 'Discuss this task' in e.payload.get('text','')]
            assert len(events)==1 and item['id'] in events[0].payload['text']
            assert host.executions.list(item['id'])==[]
    finally:host.store.close()


def test_items_api_includes_execution_entry_hint(case):
    from fastapi.testclient import TestClient
    from attention.api.routes import create_app

    host=build_host(case.paths,RuntimeSettings())
    app=create_app(host,case.paths,RuntimeSettings())
    origin='http://127.0.0.1:8765'
    app.state.auth.bind_origin(origin)
    headers={'Authorization':'Bearer '+app.state.auth.ui_token,'Origin':origin}
    ref=Inbox(host.store).receive_user_message('Synthetic',USER)
    item=host.ledger.create_item({'title':'Task context'},USER,[ref])
    execution=host.executions.create(item['id'],'Work','Result',USER,mode='managed')
    try:
        with TestClient(app,base_url=origin) as client:
            data=client.get('/v1/items',headers=headers).json()
            matched=next(value for value in data['items'] if value['id']==item['id'])
            assert matched['execution_entry']['state']=='single'
            assert matched['execution_entry']['entries'][0]['execution_id']==execution['execution_id']
    finally:
        host.store.close()
