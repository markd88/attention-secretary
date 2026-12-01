"""Credential-free public fetches use pinned DNS and approved/discovered URLs, not ambient browsing."""
import http.client
from html.parser import HTMLParser
import ipaddress
import json
import re
import socket
from urllib.parse import urlparse, urljoin, urldefrag

from attention import tls
from attention.research.sources import public_uri

MAX_BODY = 4 * 1024 * 1024


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []
    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            self.urls.extend(value for key, value in attrs if key.lower() == "href" and value)


def resolve_public(host, port):
    return list(dict.fromkeys(row[4][0] for row in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)))


class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, port, address):
        super().__init__(host, port, timeout=15, context=tls.context())
        self.address = address
    def connect(self):
        raw = socket.create_connection((self.address, self.port), timeout=self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


class PinnedHTTP(http.client.HTTPConnection):
    def __init__(self, host, port, address):
        super().__init__(host, port, timeout=15)
        self.address = address
    def connect(self):
        self.sock = socket.create_connection((self.address, self.port), timeout=self.timeout)


class OwnedResponse:
    def __init__(self, connection, response):
        self.connection, self.response, self.status = connection, response, response.status
    def read(self, size):
        return self.response.read(size)
    def getheader(self, name):
        return self.response.getheader(name)
    def close(self):
        self.response.close()
        self.connection.close()


class HTTPTransport:
    def open(self, parsed, addresses):
        kind = PinnedHTTPS if parsed.scheme == "https" else PinnedHTTP
        connection = kind(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80), addresses[0])
        try:
            connection.request("GET", (parsed.path or "/") + ("?" + parsed.query if parsed.query else ""),
                               headers={"User-Agent": "LocalResearchClient/1.0", "Accept-Encoding": "identity"})
            return OwnedResponse(connection, connection.getresponse())
        except Exception:
            connection.close()
            raise


class PublicSourceFetcher:
    def __init__(self, policy, sources, resolver=resolve_public, transport=None):
        self.policy, self.sources, self.resolver = policy, sources, resolver
        self.transport = transport or HTTPTransport()

    def _allowed_urls(self, context, contract):
        allowed = {urldefrag(uri)[0] for uri in contract.get("input_refs", []) if uri.startswith(("https://", "http://"))}
        with self.sources.store.transaction() as connection:
            rows = connection.execute("SELECT source_id FROM sources WHERE goal_id=?", (context.goal_id,)).fetchall()
        for row in rows:
            captured = self.sources.read(row[0], context)
            if not captured["uri"].startswith(("https://", "http://")):
                continue
            allowed.add(urldefrag(captured["uri"])[0])
            links = Links()
            links.feed(captured["body"])
            links.urls.extend(re.findall(r"\]\((https?://[^\s)]+)\)", captured["body"]))
            allowed.update(urldefrag(urljoin(captured["uri"], uri))[0] for uri in links.urls)
        return allowed

    def fetch(self, context, url):
        if context.role != "worker" or self.policy.check(context, "fetch_source", {}).verdict != "allow":
            raise PermissionError("Public fetch requires an authorized research worker")
        with self.sources.store.transaction() as connection:
            contract = json.loads(connection.execute("SELECT contract_json FROM goal_contracts WHERE goal_id=?", (context.goal_id,)).fetchone()[0])
            grant = json.loads(connection.execute("SELECT scope_json FROM task_grants WHERE grant_id=?", (context.grant_id,)).fetchone()[0])
        if contract["task_kind"] != "research":
            raise PermissionError("Code commands have no research/network authority")
        current = urldefrag(url)[0]
        if current not in self._allowed_urls(context, contract):
            raise PermissionError("URL was not approved or discovered in captured sources")
        redirects = []
        for _ in range(6):
            public_uri(current)
            parsed = urlparse(current)
            if parsed.hostname not in grant["source_hosts"]:
                raise PermissionError("Redirect/source host exceeds the task scope")
            if parsed.port not in {None, 80 if parsed.scheme == "http" else 443}:
                raise ValueError("Only standard public HTTP ports are supported")
            addresses = self.resolver(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
            if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
                raise ValueError("DNS must resolve entirely to public addresses")
            if self.policy.check(context, "fetch_source", {}).verdict != "allow":
                raise PermissionError("Fetch authority changed")
            response = self.transport.open(parsed, addresses)
            try:
                if response.status in {301, 302, 303, 307, 308}:
                    location = response.getheader("Location")
                    if not location:
                        raise ValueError("Redirect is missing a destination")
                    redirects.append(current)
                    current = urldefrag(urljoin(current, location))[0]
                    continue
                if response.status != 200 or response.getheader("Content-Encoding") not in {None, "identity"}:
                    raise ValueError("Source was not a supported uncompressed public response")
                body = response.read(MAX_BODY + 1)
                if len(body) > MAX_BODY:
                    raise ValueError("Source exceeds 4 MiB; not truncated")
                body.decode("utf-8")
                if self.policy.check(context, "fetch_source", {}).verdict != "allow":
                    raise PermissionError("Fetch authority changed before registration")
                return self.sources.register(context.goal_id, current, body, {"capture": "text", "redirects": redirects,
                                             "captured_at": self.sources.store.clock.now().isoformat(), "video_watched": False})
            finally:
                response.close()
        raise ValueError("Source redirect limit exceeded")
