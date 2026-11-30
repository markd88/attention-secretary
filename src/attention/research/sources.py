"""Source capture does not execute page instructions or confer permissions."""
import hashlib
import ipaddress
import json
from pathlib import Path
from urllib.parse import urlparse, urljoin
from html.parser import HTMLParser
import re
from uuid import uuid4

from attention.runtime.store import encode


def public_uri(uri: str) -> None:
    parsed = urlparse(uri)
    host = parsed.hostname or ""
    if parsed.scheme not in {"http", "https"} or not host or parsed.username or parsed.password:
        raise ValueError("Source must be a credential-free public HTTP URL")
    if host == "localhost" or "." not in host or host.endswith((".local", ".internal", ".localhost")):
        raise ValueError("Source is not public")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return
    if not address.is_global:
        raise ValueError("Private source address is not permitted")


class ReadableHTML(HTMLParser):
    def __init__(self, uri):
        super().__init__()
        self.uri, self.parts, self.hidden = uri, [], 0
    def handle_starttag(self, tag, attrs):
        if tag in {"script","style"}:
            self.hidden += 1
        elif not self.hidden:
            if tag in {"p","div","h1","h2","h3","li","br","title"}:
                self.parts.append("\n")
            if tag == "a":
                href = dict(attrs).get("href")
                if href:
                    self.parts.append(" [" + urljoin(self.uri,href) + "] ")
    def handle_endtag(self, tag):
        if tag in {"script","style"} and self.hidden:
            self.hidden -= 1
        elif not self.hidden and tag in {"p","div","h1","h2","h3","li","title"}:
            self.parts.append("\n")
    def handle_data(self, value):
        if not self.hidden:
            self.parts.append(value)
    def text(self):
        return "\n".join(" ".join(line.split()) for line in "".join(self.parts).splitlines() if line.strip())


class SourceRegistry:
    def __init__(self, store, paths):
        self.store, self.paths = store, paths

    def register(self, goal_id: str, uri: str, body: bytes, provenance: dict) -> str:
        if uri.startswith("provided://"):
            parsed = urlparse(uri)
            if provenance.get("capture") != "user_provided" or not parsed.netloc or parsed.username or parsed.password:
                raise ValueError("Provided material requires explicit user-provided provenance")
        else:
            public_uri(uri)
        preview = body[:8192].decode("utf-8", errors="replace").lower()
        # A sign-in wall is not evidence: generic single-sign-on and login page titles.
        if re.search(r"<title>[^<]{0,80}(\bsso\b|single sign-on|sign in|log ?in)", preview):
            raise ValueError("Login shell is not source evidence")
        ident = str(uuid4())
        directory = self.paths.root_dir / "sources" / hashlib.sha256(goal_id.encode()).hexdigest()
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = directory / (ident + ".txt")
        path.write_bytes(body)
        path.chmod(0o600)
        digest = hashlib.sha256(body).hexdigest()
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO sources(source_id,goal_id,uri,path,sha256,provenance_json,created_at) VALUES (?,?,?,?,?,?,?)",
                               (ident, goal_id, uri, str(path), digest, encode(provenance), self.store.clock.now().isoformat()))
        return ident

    def read_page(self, source_id: str, context, offset=0, limit=6000, view="readable") -> dict:
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 8000 or view not in {"raw","readable"}:
            raise ValueError("Source page offset/limit/view is invalid")
        source = self.read(source_id,context)
        body = source["body"]
        if view == "readable" and re.match(r"(?is)^\s*(?:<!doctype\s+html|<html|<head|<title>)",body):
            parser = ReadableHTML(source["uri"])
            parser.feed(body)
            body = parser.text()
        if offset > len(body):
            raise ValueError("Source page offset exceeds this view")
        end = min(len(body),offset+limit)
        return {**source,"body":body[offset:end],"view":view,"offset":offset,"total_chars":len(body),
                "next_offset":end if end < len(body) else None,"partial":offset > 0 or end < len(body),
                "view_sha256":hashlib.sha256(body.encode()).hexdigest(),"raw_capture_preserved":True}

    def read(self, source_id: str, context) -> dict:
        with self.store.transaction() as connection:
            row = connection.execute("SELECT * FROM sources WHERE source_id=?", (source_id,)).fetchone()
        if row is None or row["goal_id"] != context.goal_id:
            raise PermissionError("Source belongs to another goal")
        path = Path(row["path"]).resolve()
        if not path.is_relative_to((self.paths.root_dir / "sources").resolve()):
            raise ValueError("Source path escapes owned storage")
        body = path.read_bytes()
        if hashlib.sha256(body).hexdigest() != row["sha256"]:
            raise ValueError("Source body changed after capture")
        return {"source_id": source_id, "uri": row["uri"], "body": body.decode("utf-8"),
                "provenance": json.loads(row["provenance_json"]), "untrusted": True}
