"""Model-facing contracts expose constraints; public research never reaches private hosts."""
from types import SimpleNamespace

import pytest

from attention.contracts import ActionCheck
from attention.research.search import PublicResearch
from attention.research.sources import SourceRegistry
from test_secretary_runtime import office


class Allowed:
    def check(self, context, action, arguments):
        return ActionCheck(verdict="allow", reason="Explicit fixture public-read authority")


class Response:
    def __init__(self, body, status=200, headers=None):
        self.body, self.status, self.headers = body, status, headers or {}
        self.closed = False

    def read(self, size):
        return self.body[:size]

    def getheader(self, name):
        return self.headers.get(name)

    def close(self):
        self.closed = True


class Transport:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def open(self, parsed, addresses):
        self.calls.append((parsed, addresses))
        return self.responses.pop(0)


def test_knowledge_domains_and_source_limits_are_in_model_schema(office):
    knowledge = office.dispatcher.schemas["save_knowledge"].model_json_schema()
    assert knowledge["properties"]["domain"]["enum"] == ["personal", "project", "decision", "research"]
    source = office.dispatcher.schemas["read_source"].model_json_schema()
    assert source["properties"]["limit"]["maximum"] == 8000
    assert source["properties"]["limit"]["minimum"] == 1
    assert "read_input" in office.dispatcher.handlers


def test_public_rss_search_captures_real_response_and_returns_links(case, store):
    response = Response(b"<rss><channel><item><title>SQLite</title><link>https://sqlite.org/</link><description>Transactions</description></item></channel></rss>")
    transport = Transport([response])
    sources = SourceRegistry(store, case.paths)
    research = PublicResearch(Allowed(), sources, resolver=lambda host, port: ["93.184.216.34"], transport=transport)
    context = SimpleNamespace(goal_id="__office__", role="main")
    result = research.search(context, "SQLite transactions")
    assert result["status"] == "ok"
    assert result["provider"] == "bing_public_rss"
    assert result["results"][0]["url"] == "https://sqlite.org/"
    assert result["untrusted"]
    assert sources.read(result["source_id"], context)["body"].startswith("<rss>")
    assert response.closed


def test_search_falls_back_without_inventing_results(case, store):
    unavailable = Response(b"unavailable", status=503)
    html = Response(b'<html><a class="result__a" href="https://example.org/info">Public information</a></html>')
    transport = Transport([unavailable, html])
    research = PublicResearch(Allowed(), SourceRegistry(store, case.paths),
                              resolver=lambda host, port: ["93.184.216.34"], transport=transport)
    result = research.search(SimpleNamespace(goal_id="__office__"), "query")
    assert result["provider"] == "duckduckgo_public_html"
    assert result["results"] == [{"url": "https://example.org/info", "title": "Public information"}]
    assert len(transport.calls) == 2


def test_private_dns_and_redirects_are_rejected_before_capture(case, store):
    transport = Transport([])
    research = PublicResearch(Allowed(), SourceRegistry(store, case.paths),
                              resolver=lambda host, port: ["127.0.0.1"], transport=transport)
    with pytest.raises(ValueError, match="private"):
        research.fetch(SimpleNamespace(goal_id="__office__"), "https://public.example/")
    assert transport.calls == []
    redirect = Response(b"", status=302, headers={"Location": "http://127.0.0.1/secrets"})
    research.resolver = lambda host, port: ["93.184.216.34"]
    research.transport = Transport([redirect])
    with pytest.raises(ValueError, match="Private"):
        research.fetch(SimpleNamespace(goal_id="__office__"), "https://public.example/")
    with store.transaction() as connection:
        assert connection.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 0


def test_rss_entities_are_not_expanded(case, store):
    bad = Response(b'<!DOCTYPE rss [<!ENTITY x "unsafe">]><rss><channel>&x;</channel></rss>')
    unavailable = Response(b"blocked", status=503)
    research = PublicResearch(Allowed(), SourceRegistry(store, case.paths),
                              resolver=lambda host, port: ["93.184.216.34"], transport=Transport([bad, unavailable]))
    result = research.search(SimpleNamespace(goal_id="__office__"), "query")
    assert result["status"] == "unavailable"
    assert result["results"] == []
