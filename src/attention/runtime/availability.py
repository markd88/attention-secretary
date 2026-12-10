"""Whether the secretary can actually think right now. Offline is reported honestly, never faked."""
from __future__ import annotations

from datetime import timedelta
import socket
import time
from urllib.parse import urlparse

NETWORK_OK_RECHECK = 30
NETWORK_RETRY_START, NETWORK_RETRY_CAP = 5, 300
MODEL_RETRY_START, MODEL_RETRY_CAP = 60, 1800
DEFAULT_TARGET = ("api.anthropic.com", 443)
SHOW_OFFLINE_AFTER = 60   # awake seconds of failing checks before the window says so: a false badge looks like a bug
SLEPT_AFTER = 30          # the wall clock ran this far ahead of awake time: the Mac slept


def tcp_probe(target) -> bool:
    """Reach the model endpoint's host without sending credentials or spending tokens."""
    try:
        with socket.create_connection(target, timeout=3):
            return True
    except OSError:
        return False


class Availability:
    def __init__(self, clock, probe=tcp_probe, monotonic=time.monotonic):
        self.clock, self.probe, self.monotonic = clock, probe, monotonic
        self.network_ok, self.network_failures, self.next_probe = True, 0, None
        self.failing_since = None   # awake time of the first failed check in the current run of failures
        self.model_failures, self.model_retry_at = 0, None
        self._asleep_offset = None

    def _woke(self) -> bool:
        """True once after the Mac slept. Awake time (monotonic) stops during sleep; the wall clock doesn't."""
        offset = self.clock.now().timestamp() - self.monotonic()
        slept = self._asleep_offset is not None and offset - self._asleep_offset > SLEPT_AFTER
        self._asleep_offset = offset
        return slept

    def _forget(self):
        """Evidence from before sleep is stale: check again now and start counting over."""
        self.network_failures, self.next_probe, self.failing_since = 0, None, None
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
        self.woke()
        now = self.clock.now()
        if self.next_probe is not None and now < self.next_probe:
            return self.network_ok
        self.network_ok = bool(self.probe(self.target(profile, env)))
        if self.network_ok:
            self.network_failures, self.failing_since = 0, None
            delay = NETWORK_OK_RECHECK
        else:
            if self.failing_since is None:
                self.failing_since = self.monotonic()
            self.network_failures += 1
            delay = min(NETWORK_RETRY_CAP, NETWORK_RETRY_START * 2 ** (self.network_failures - 1))
        self.next_probe = now + timedelta(seconds=delay)
        return self.network_ok

    def record_model_failure(self):
        self.model_failures += 1
        delay = min(MODEL_RETRY_CAP, MODEL_RETRY_START * 2 ** (self.model_failures - 1))
        self.model_retry_at = self.clock.now() + timedelta(seconds=delay)

    def record_reachable(self):
        """The secretary just answered: the network and the model work, whatever the last check said."""
        self.network_ok, self.network_failures, self.failing_since = True, 0, None
        self.next_probe = self.clock.now() + timedelta(seconds=NETWORK_OK_RECHECK)
        self.record_model_success()

    def record_model_success(self):
        self.model_failures, self.model_retry_at = 0, None

    def can_work(self) -> bool:
        """Whether the Host should hand the secretary work now (stricter than the badge, which waits for evidence)."""
        return self.network_ok and not (self.model_retry_at is not None and self.clock.now() < self.model_retry_at)

    def woke(self) -> bool:
        """Whether the Mac slept since the last call; other periodic work (the update check) uses this too."""
        slept = self._woke()
        if slept:
            self._forget()
        return slept

    def state(self, configured=True, enabled=True) -> dict:
        reason, retry_at = None, None
        if not configured:
            reason = "unconfigured"
        elif not enabled:
            reason = "disabled"
        elif (not self.network_ok and self.failing_since is not None
              and self.monotonic() - self.failing_since >= SHOW_OFFLINE_AFTER):
            reason = "network"
            retry_at = self.next_probe
        elif self.model_retry_at is not None and self.clock.now() < self.model_retry_at:
            reason = "model"
            retry_at = self.model_retry_at
        return {"online": reason is None, "reason": reason, "retry_at": retry_at.isoformat() if retry_at else None}
