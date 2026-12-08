"""Which build of Attention this is: the stable app users install, or the dev app its author tries changes in.

The channel is fixed when the app is built, never switched at runtime: `scripts/build_backend.py --channel dev`
rewrites the CHANNEL line below in a temporary copy of the sources. The committed value is always "stable".
"""
from __future__ import annotations

from pathlib import Path
import sys

CHANNEL = "stable"

_LABELS = {"stable": "ai.attention.host", "dev": "ai.attention.host.dev"}
_FOLDERS = {"stable": ".attention", "dev": ".attention-dev"}


def _check(channel: str) -> str:
    if channel not in _LABELS:
        raise ValueError(f"Unknown channel: {channel!r}")
    return channel


def service_label(channel: str = CHANNEL) -> str:
    """The LaunchAgent label of this channel's background service."""
    return _LABELS[_check(channel)]


def default_root(channel: str = CHANNEL, home: Path | None = None) -> Path:
    """This channel's data folder."""
    return (home or Path.home()) / _FOLDERS[_check(channel)]


def cli_default_root(frozen: bool | None = None, home: Path | None = None) -> Path:
    """The packaged backend uses its channel's folder; running from source never defaults to the stable data."""
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    return default_root(CHANNEL if frozen else "dev", home)
