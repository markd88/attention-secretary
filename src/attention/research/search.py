"""Public, credential-free research with captured search evidence and pinned DNS."""
from html.parser import HTMLParser
import ipaddress
from urllib.parse import parse_qs, urlencode, urljoin, urlparse
from xml.etree import ElementTree

from attention.research.fetch import HTTPTransport, MAX_BODY, resolve_public
from attention.research.sources import public_uri


class SearchResults(HTMLParser):
    def __init__(self):
        super().__init__()
        self.results = []
        self.active = None

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "a" and "result__a" in values.get("class", "").split():
            href = urljoin("https://html.duckduckgo.com", values.get("href", ""))
            parsed = urlparse(href)
            if parsed.hostname in {"duckduckgo.com", "html.duckduckgo.com"}:
                href = parse_qs(parsed.query).get("uddg", [""])[0]
            try:
                public_uri(href)
            except ValueError:
                return
            self.active = {"url": href, "title": ""}

    def handle_data(self, value):
        if self.active is not None:
            self.active["title"] += value

    def handle_endtag(self, tag):
        if tag == "a" and self.active is not None:
            self.active["title"] = " ".join(self.active["title"].split())
            if self.active["title"]:
                self.results.append(self.active)
            self.active = None


class PublicResearch:
    def __init__(self, policy, sources, resolver=resolve_public, transport=None):
        self.policy, self.sources = policy, sources
        self.resolver, self.transport = resolver, transport or HTTPTransport()

    def _allow(self, context):
        if self.policy.check(context, "research_public", {}).verdict != "allow":
            raise PermissionError("Public research is not authorized")

    def fetch(self, context, url):
        self._allow(context)
        if not isinstance(url, str) or len(url) > 8000:
            raise ValueError("Invalid public URL")
        current, redirects = url, []
        for _ in range(6):
            self._allow(context)
            public_uri(current)
            parsed = urlparse(current)
            if parsed.port not in {None, 80 if parsed.scheme == "http" else 443}:
                raise ValueError("Only standard public HTTP ports are supported")
            addresses = self.resolver(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
            if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
                raise ValueError("Research cannot reach private network addresses")
            response = self.transport.open(parsed, addresses)
            try:
                if response.status in {301, 302, 303, 307, 308}:
                    location = response.getheader("Location")
                    if not location:
                        raise ValueError("Redirect destination is missing")
                    redirects.append(current)
                    current = urljoin(current, location)
                    continue
                if response.status != 200 or response.getheader("Content-Encoding") not in {None, "identity"}:
                    raise ValueError("Public source is unavailable or needs unsupported decoding")
                raw = response.read(MAX_BODY + 1)
                if len(raw) > MAX_BODY:
                    raise ValueError("Public source is too large")
                raw.decode("utf-8")
                self._allow(context)
                source_id = self.sources.register(
                    context.goal_id, current, raw,
                    {"capture": "text", "redirects": redirects,
                     "captured_at": self.sources.store.clock.now().isoformat(),
                     "video_watched": False},
                )
                return source_id
            finally:
                response.close()
        raise ValueError("Too many research redirects")

    def search(self, context, query, limit=8):
        if not isinstance(query, str) or not query.strip() or len(query) > 500:
            raise ValueError("Search needs a bounded, non-sensitive query")
        if type(limit) is not int or not 1 <= limit <= 12:
            raise ValueError("Invalid search result limit")
        providers = [
            ("bing_public_rss", "https://www.bing.com/search?" + urlencode({"q": query, "format": "rss"})),
            ("duckduckgo_public_html", "https://html.duckduckgo.com/html/?" + urlencode({"q": query})),
        ]
        failures = []
        for provider, url in providers:
            try:
                source_id = self.fetch(context, url)
                source = self.sources.read(source_id, context)
                if provider == "bing_public_rss":
                    if "<!ENTITY" in source["body"].upper() or "<!DOCTYPE" in source["body"].upper():
                        raise ValueError("Search response contains an unsupported document declaration")
                    root = ElementTree.fromstring(source["body"])
                    results = []
                    for item in root.findall("./channel/item"):
                        link, title = item.findtext("link"), item.findtext("title")
                        if link and title:
                            public_uri(link)
                            results.append({"url": link, "title": title, "snippet": item.findtext("description") or ""})
                else:
                    parser = SearchResults()
                    parser.feed(source["body"])
                    results = parser.results
                if results:
                    return {
                        "status": "ok", "query": query, "source_id": source_id,
                        "provider": provider, "results": results[:limit], "untrusted": True,
                        "captured_at": source["provenance"]["captured_at"],
                    }
                failures.append({"provider": provider, "reason": "No parseable results"})
            except PermissionError:
                raise
            except (OSError, ValueError, ElementTree.ParseError):
                failures.append({"provider": provider, "reason": "Search source was unavailable"})
        return {"status": "unavailable", "results": [], "providers": failures,
                "reason": "Public search is unavailable; do not invent current findings"}
