"""Whether the secretary can actually think right now. Offline is reported honestly, never faked."""
from __future__ import annotations

from datetime import timedelta
import socket
from urllib.parse import urlparse

NETWORK_OK_RECHECK = 30
NETWORK_RETRY_START, NETWORK_RETRY_CAP = 5, 300
MODEL_RETRY_START, MODEL_RETRY_CAP = 60, 1800
DEFAULT_TARGET = ("api.anthropic.com", 443)


def tcp_probe(target) -> bool:
    """Reach the model endpoint's host without sending credentials or spending tokens."""
    try:
        with socket.create_connection(target, timeout=3):
            return True
    except OSError:
        return False


class Availability:
    def __init__(self, clock, probe=tcp_probe):
        self.clock, self.probe = clock, probe
        self.network_ok, self.network_failures, self.next_probe = True, 0, None
        self.model_failures, self.model_retry_at = 0, None

    @staticmethod
    def target(profile, env=None):
        """Probe the host Claude will actually call: an explicit profile's gateway, else the Terminal's/settings'."""
        base = (getattr(profile, "host_env", None) or {}).get("ANTHROPIC_BASE_URL") or (env or {}).get("ANTHROPIC_BASE_URL")
        if not base:
            return DEFAULT_TARGET
        parsed = urlparse(base)
        if not parsed.hostname:
            return DEFAULT_TARGET
        return parsed.hostname, parsed.port or (80 if parsed.scheme == "http" else 443)

    def check_network(self, profile, env=None) -> bool:
        now = self.clock.now()
        if self.next_probe is not None and now < self.next_probe:
            return self.network_ok
        self.network_ok = bool(self.probe(self.target(profile, env)))
        if self.network_ok:
            self.network_failures = 0
            delay = NETWORK_OK_RECHECK
        else:
            self.network_failures += 1
            delay = min(NETWORK_RETRY_CAP, NETWORK_RETRY_START * 2 ** (self.network_failures - 1))
        self.next_probe = now + timedelta(seconds=delay)
        return self.network_ok

    def record_model_failure(self):
        self.model_failures += 1
        delay = min(MODEL_RETRY_CAP, MODEL_RETRY_START * 2 ** (self.model_failures - 1))
        self.model_retry_at = self.clock.now() + timedelta(seconds=delay)

    def record_model_success(self):
        self.model_failures, self.model_retry_at = 0, None

    def state(self, configured=True, enabled=True) -> dict:
        reason, retry_at = None, None
        if not configured:
            reason = "unconfigured"
        elif not enabled:
            reason = "disabled"
        elif not self.network_ok:
            reason = "network"
            retry_at = self.next_probe
        elif self.model_retry_at is not None and self.clock.now() < self.model_retry_at:
            reason = "model"
            retry_at = self.model_retry_at
        return {"online": reason is None, "reason": reason, "retry_at": retry_at.isoformat() if retry_at else None}
