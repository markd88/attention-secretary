"""Where Attention is published, and the once-a-day "is there a newer version?" check.

The check asks GitHub for the latest release's version number and its few lines of notes: no account, no data about the user or their
work is sent. It never installs anything; the user updates with `attention update` (or the DMG). It is skipped until
REPOSITORY is filled in.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import urllib.request

from attention import __version__, tls
from attention.channel import CHANNEL

NOTES = Path(__file__).parent / "resources" / "release-notes"   # <version>.md: 「## 中文」 and 「## English」 lists
NOTE_LANGUAGES = {"中文": "zh", "english": "en"}


def notes(text: str) -> dict:
    """What a version changed, in the user's words, by interface language: the lines under 「## 中文」 and 「## English」."""
    found, language = {"zh": [], "en": []}, None
    for line in (text or "").splitlines():
        if line.startswith("#"):
            language = NOTE_LANGUAGES.get(line.lstrip("#").strip().lower())
        elif language and line.strip().startswith(("- ", "* ")):
            found[language].append(line.strip()[2:].strip()[:200])
    return {key: lines[:6] for key, lines in found.items()}


def bundled_notes(version: str = __version__) -> dict:
    try:
        return notes((NOTES / f"{version}.md").read_text(encoding="utf-8"))
    except OSError:
        return {"zh": [], "en": []}


# "owner/name" of the public GitHub repository. Empty until the project is published (see RELEASING.md).
REPOSITORY = ""
CHECK_EVERY = timedelta(hours=24)
CHECK_ON_WAKE = timedelta(hours=3)   # on start or after the Mac wakes, check again if the last check is this old


def parse(version: str):
    match = re.match(r"^v?(\d+)\.(\d+)\.(\d+)", version or "")
    return tuple(int(part) for part in match.groups()) if match else None


def latest_release(repository: str = REPOSITORY, opener=urllib.request.urlopen) -> dict | None:
    if not repository:
        return None
    request = urllib.request.Request(f"https://api.github.com/repos/{repository}/releases/latest",
                                     headers={"Accept": "application/vnd.github+json", "User-Agent": "Attention-update-check"})
    with opener(request, timeout=8, context=tls.context()) as response:
        body = json.load(response)
    return {"version": str(body.get("tag_name", "")).lstrip("v"), "url": body.get("html_url"),
            "notes": (body.get("body") or "")[:2000]}


class UpdateCheck:
    def __init__(self, store, clock, fetch=latest_release, root=None):
        self.store, self.clock, self.fetch, self.root = store, clock, fetch, root
        self.nudged = True   # a start counts like a wake

    def nudge(self) -> None:
        self.nudged = True

    def _setting(self, key):
        with self.store.transaction() as connection:
            row = connection.execute("SELECT value_json FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def _save(self, key, value):
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO settings(key,value_json) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                               (key, json.dumps(value)))

    def due(self) -> bool:
        last = self._setting("update_check") or {}
        if not REPOSITORY or CHANNEL == "dev":  # the dev app is never updated to the stable one
            return False
        try:
            age = self.clock.now() - datetime.fromisoformat(last["checked_at"])
            return age >= CHECK_EVERY or (self.nudged and age >= CHECK_ON_WAKE)
        except (KeyError, ValueError, TypeError):
            return True

    def run(self) -> None:
        """Called from a worker thread when due; network errors just wait for the next day."""
        self.nudged = False
        try:
            found, error = self.fetch(), None
        except Exception:  # offline, rate limited, repository renamed: try again tomorrow
            found, error = None, True
        self._save("update_check", {"checked_at": self.clock.now().isoformat(), **(found or {}), **({"error": True} if error else {})})

    def _downloaded(self) -> str | None:
        """The version the app's updater downloaded and verified, waiting for a restart (~/.attention/updates)."""
        if self.root is None:
            return None
        try:
            return json.loads((Path(self.root) / "updates" / "ready.json").read_text(encoding="utf-8")).get("version")
        except (OSError, ValueError, AttributeError):
            return None

    def state(self) -> dict:
        last = self._setting("update_check") or {}
        latest = last.get("version")
        newer = bool(latest and parse(latest) and parse(__version__) and parse(latest) > parse(__version__))
        return {"current": __version__, "latest": latest if newer else None, "url": last.get("url") if newer else None,
                "downloaded": bool(newer and self._downloaded() == latest),
                "published": bool(REPOSITORY), "checked_at": last.get("checked_at"),
                "error": bool(last.get("error")),
                "notes": bundled_notes(), "latest_notes": notes(last.get("notes", "")) if newer else {"zh": [], "en": []}}
