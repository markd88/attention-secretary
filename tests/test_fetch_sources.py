"""Public research fetches cannot follow private DNS, redirect out of scope or invent egress URLs."""
import io
import json

import pytest

from conftest import component
from test_authorization import setup_goal


class Response:
    def __init__(self, body=b"<title>Public project</title>", status=200, location=None):
        self.body = io.BytesIO(body)
        self.status = status
        self.location = location
    def read(self, count):
        return self.body.read(count)
    def getheader(self, name):
        return self.location if name.lower() == "location" else None
    def close(self):
        pass


class Transport:
    def __init__(self, responses):
        self.responses = iter(responses)
    def open(self, parsed, addresses):
        return next(self.responses)


def fixture(case, store, responses, addresses=None):
    item = setup_goal(case, store, role="worker")
    with store.transaction() as connection:
        goal = json.loads(connection.execute("SELECT contract_json FROM goal_contracts WHERE goal_id='g1'").fetchone()[0])
        goal["input_refs"] = ["https://example.org/start"]
        connection.execute("UPDATE goal_contracts SET contract_json=? WHERE goal_id='g1'", (json.dumps(goal),))
        scope = json.loads(connection.execute("SELECT scope_json FROM task_grants WHERE grant_id=?", (item.grant_id,)).fetchone()[0])
        scope["actions"].append("fetch_source")
        connection.execute("UPDATE task_grants SET scope_json=? WHERE grant_id=?", (json.dumps(scope), item.grant_id))
    sources = component("attention.research.sources").SourceRegistry(store, case.paths)
    fetcher = component("attention.research.fetch").PublicSourceFetcher(item.policy, sources, resolver=lambda host, port: addresses or ["93.184.216.34"], transport=Transport(responses))
    return item, sources, fetcher


def test_fetch_captures_public_body_as_untrusted_evidence(case, store):
    item, sources, fetcher = fixture(case, store, [Response()])
    ident = fetcher.fetch(item.context, "https://example.org/start")
    captured = sources.read(ident, item.context)
    assert captured["body"] == "<title>Public project</title>"
    assert captured["untrusted"] is True
    assert captured["provenance"]["capture"] == "text"


def test_private_dns_answer_cannot_become_source(case, store):
    item, sources, fetcher = fixture(case, store, [Response()], ["127.0.0.1"])
    with pytest.raises(ValueError):
        fetcher.fetch(item.context, "https://example.org/start")
    with store.transaction() as connection:
        assert connection.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 0


def test_redirect_outside_approved_hosts_is_blocked(case, store):
    item, sources, fetcher = fixture(case, store, [Response(status=302, location="https://outside.example/private")])
    with pytest.raises(PermissionError):
        fetcher.fetch(item.context, "https://example.org/start")


def test_model_cannot_append_private_state_to_egress_url(case, store):
    item, sources, fetcher = fixture(case, store, [Response()])
    with pytest.raises(PermissionError):
        fetcher.fetch(item.context, "https://example.org/start?private_task=secret")


def test_same_host_link_from_captured_source_can_be_followed(case, store):
    item, sources, fetcher = fixture(case, store, [Response(b'<title>Public</title><a href="/project">Project</a>'), Response(b"Public details")])
    fetcher.fetch(item.context, "https://example.org/start")
    ident = fetcher.fetch(item.context, "https://example.org/project")
    assert sources.read(ident, item.context)["body"] == "Public details"
