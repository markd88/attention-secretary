"""Removing global pause means automatic standby, not hiding a still-blocked engine."""
from conftest import component
from test_api import api


def test_global_pause_and_resume_controls_are_removed(case,store):
    app,client,headers,host,model = api(case,store)
    for action in ('pause','resume'):
        assert client.post('/v1/control',headers=headers,json={'action':action}).status_code == 400
    assert model.calls == []


def test_startup_starts_no_model_and_leaves_user_files_alone(case,store):
    store.close()
    before = case.outside.read_bytes()
    host = component('attention.daemon').build_host(case.paths,component('attention.contracts').RuntimeSettings())
    try:
        with host.store.transaction() as connection:
            assert connection.execute('SELECT COUNT(*) FROM runs').fetchone()[0] == 0
        assert case.outside.read_bytes() == before
    finally:
        host.store.close()


def test_served_work_window_has_no_global_pause_button(case,store):
    from html.parser import HTMLParser
    class Buttons(HTMLParser):
        def __init__(self):
            super().__init__(); self.ids = []
        def handle_starttag(self,tag,attrs):
            if tag == 'button': self.ids.append(dict(attrs).get('id'))
    app,client,headers,host,model = api(case,store)
    parser = Buttons(); parser.feed(client.get('/').text)
    assert 'pause' not in parser.ids
    assert 'refresh' not in parser.ids and 'close-detail' in parser.ids  # page parsed; it auto-refreshes, no button
