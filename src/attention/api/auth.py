"""Separate UI and Run capabilities. A worker token can never become user authority."""
import hashlib
import secrets
from urllib.parse import urlparse

from fastapi import HTTPException

from attention.contracts import ActorContext


class LocalAuth:
    def __init__(self, host):
        self.host = host
        self.ui_token = secrets.token_urlsafe(32)
        self.origin = "http://127.0.0.1:0"
        self.run_tokens = {}

    def bind_origin(self, origin: str) -> None:
        parsed = urlparse(origin)
        if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port:
            raise ValueError("Local service origin must be loopback")
        self.origin = origin.rstrip("/")
        self.host.dispatcher.endpoint = {"origin": self.origin}
        self.host.dispatcher.token_issuer = self.issue_run
        if hasattr(self.host.adapter, "dispatcher"):
            self.host.adapter.dispatcher = self.host.dispatcher

    def issue_run(self, context) -> str:
        token = secrets.token_urlsafe(32)
        self.run_tokens[hashlib.sha256(token.encode()).hexdigest()] = context
        return token

    def require_user(self, request, write=False) -> ActorContext:
        token = self._token(request)
        if not secrets.compare_digest(token, self.ui_token):
            if hashlib.sha256(token.encode()).hexdigest() in self.run_tokens:
                raise HTTPException(403, "Run capability cannot perform user control")
            raise HTTPException(401, "Local UI authentication required")
        origin = request.headers.get("origin")
        if origin and origin != self.origin:
            raise HTTPException(403, "Origin is not allowed")
        if write and origin != self.origin:
            raise HTTPException(403, "User writes require the local UI origin")
        return ActorContext(kind="user", actor_id="ui", run_id=None)

    def require_run(self, request):
        token = self._token(request)
        context = self.run_tokens.get(hashlib.sha256(token.encode()).hexdigest())
        if context is None:
            raise HTTPException(401, "Bound Run capability required")
        return context

    @staticmethod
    def _token(request) -> str:
        value = request.headers.get("authorization", "")
        if not value.startswith("Bearer "):
            raise HTTPException(401, "Bearer capability required")
        return value[7:]
