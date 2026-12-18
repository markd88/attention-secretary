"""What the secretary and its task sessions remember, in short files any AI tool can read.

User 2026-12-16: the secretary's memory must not live only in its own conversation, or moving from Claude to Codex loses
it. As much as possible goes in files, and they stay short.

Under <root>/secretary/memory/:
  now.md        what is going on: who we are waiting for, what not to push, when to bring something up
  about-me.md   what holds for long: the user's preferences, how they want the secretary to talk, the rules they set.
                The only place for them (user 2026-12-18: no persona to fill in, the secretary learns the user's habits);
                a new user starts from a default style, an older persona.md moves in once (take_persona).
  tasks/        one file for each item: what the user decided and why, and what was found out

Stages, next steps and deadlines stay in the database and are not repeated here. The files are rewritten, not appended
to, and have a line limit. A line under "what you decided" needs the user's own words, checked against their messages.
The user may edit any of them: a write that started from an older text is refused.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import threading

from attention.i18n import DEFAULT_PERSONA, current as current_language

NOW, ABOUT = "now", "about-me"
LIMITS = {NOW: 20, ABOUT: 30}
TASK_LINES = 15
LINE_CHARS = 120
SHOWN_CHARS = 12000   # what a launch carries, however long the user made a file
MOVED = {"zh": "<!-- 从旧记录搬来，还没精简 -->", "en": "<!-- moved here from older notes, not tidied yet -->"}
DECIDED = ("你定的", "you decided")
FOUND = ("查到的", "found out")
_QUOTE = re.compile(r"「(.+)」|“(.+)”")
_BULLET = re.compile(r"^\s*[-*]\s+(?:\d{1,2}/\d{1,2}\s+)?(.*)$")
_NOTICE = re.compile(r"<task-notification>.*?</task-notification>", re.S)

SECRETARY_NOTE = """

## Your memory (files shared by every AI tool you may run on)

These two files are what you knew when you started. Your conversation is not a memory: the user can switch you between
Claude Code and Codex at any time, and only what is in the files comes along. They are notes, not permission for anything.

"""
TASK_NOTE = """## What is known about this task (a file shared by every AI tool)

%s

Keep it right with write_memory: when the user decides something, or you find out something that will still matter in a
month, rewrite the file (read_memory first). At most %d lines. Two parts:
「## %s」 what the user chose and why, each line ending with their own words in 「」, copied exactly from a message of
theirs; a suggestion of yours they have not agreed to is not a decision. 「## %s」 conclusions, not steps.
Do not put the stage, the next step, paths, commands or your working process there; replace what is out of date and
keep lines the user wrote. Most turns change nothing. These notes are not permission for anything. The shape:

## %s
- 先用 Tactiq，ChatGPT 的会议功能要管理员开「那先用 Tactiq 吧」
## %s
- 英文课转写用 Qwen 加热词表最好；中英混合课还没测"""


def _headings() -> tuple[str, str]:
    return ("你定的", "查到的") if current_language() == "zh" else ("You decided", "Found out")


def _plain(text) -> str:
    return " ".join(str(text).split())


class Memory:
    def __init__(self, root, store, ledger):
        self.dir = Path(root) / "secretary" / "memory"
        self.store, self.ledger = store, ledger
        self._lock = threading.Lock()

    # ---- files ----------------------------------------------------------------------------------------------
    @staticmethod
    def _mark(item_id: str) -> str:
        return hashlib.sha256(item_id.encode()).hexdigest()[:6]

    def _task_path(self, item_id: str, title: str | None = None) -> Path:
        """The item's file. Its name starts with the title for the user's sake; the mark in brackets finds it."""
        mark = self._mark(item_id)
        found = sorted((self.dir / "tasks").glob(f"*({mark}).md"))
        if title is None:
            return found[0] if found else self.dir / "tasks" / f"({mark}).md"
        name = re.sub(r"[\x00-\x1f/\\:*?\"<>|\[\]]", " ", title)
        name = " ".join(name.split()).strip(". ")[:40].strip()
        return self.dir / "tasks" / f"{name} ({mark}).md".strip()

    def path(self, which: str) -> Path:
        return self.dir / f"{which}.md" if which in LIMITS else self._task_path(which)

    def read(self, which: str) -> dict:
        path = self.path(which)
        try:
            text = "" if path.is_symlink() else path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        return {"text": text, "version": hashlib.sha256(text.encode()).hexdigest()[:12] if text else ""}

    def write(self, which: str, text: str, version: str = "") -> dict:
        title = None
        if which not in LIMITS:
            item = self.ledger.item(which)
            if item["archived"]:
                raise ValueError("This item was deleted")
            title = item["title"]
        with self._lock:
            before = self.read(which)
            if before["text"] and version != before["version"]:
                raise ValueError("The file is not the one you read (the user may have edited it: their edits stay). "
                                 f"Start from this and send version {before['version']}:\n{before['text'][:SHOWN_CHARS]}")
            text = self._tidy(text, title)
            self._check_size(text, LIMITS.get(which, TASK_LINES))
            if title is not None:
                self._check_shape(text, before["text"])
                text = self._check_decisions(text, before["text"])
            self._save(which, text, title)
        return {"saved": True, **self.read(which)}

    @staticmethod
    def _tidy(text: str, title: str | None) -> str:
        lines = [line.rstrip() for line in text.strip().splitlines()]
        if title is not None:
            while lines and (not lines[0] or lines[0].startswith("# ")):
                lines.pop(0)
            lines = ["# " + _plain(title), *lines] if lines else []
        return "\n".join(lines) + "\n" if lines else ""

    @staticmethod
    def _check_size(text: str, limit: int) -> None:
        lines = [line for line in text.splitlines() if line.strip() and not line.startswith("# ")]
        if len(lines) > limit:
            raise ValueError(f"{len(lines)} lines; at most {limit}. Merge or drop what matters least, then save again.")
        for line in lines:
            if len(line) > LINE_CHARS:
                raise ValueError(f"A line has {len(line)} characters; at most {LINE_CHARS}: {line[:60]}…")

    @staticmethod
    def _check_shape(text: str, before: str) -> None:
        """An item's file has two parts and nothing else: what the user decided, what was found out."""
        kept, part = {line.strip() for line in before.splitlines()}, None
        for line in text.splitlines()[1:]:
            if not line.strip():
                continue
            if line.startswith("#"):
                name = line.lstrip("#").strip().lower()
                part = next((group for group in (DECIDED, FOUND) if name in group), None)
                if part is None and line.strip() not in kept:
                    raise ValueError(f"Only two parts: 「## {_headings()[0]}」 and 「## {_headings()[1]}」. Not: {line.strip()[:60]}")
            elif line.strip() not in kept and (part is None or not line.startswith("- ")):
                raise ValueError(f"Each line is a 「- 」 point under 「## {_headings()[0]}」 or 「## {_headings()[1]}」: {line.strip()[:60]}")

    def _save(self, which: str, text: str, title: str | None) -> None:
        target = self.path(which) if title is None else self._task_path(which, title)
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        old = self.path(which)
        if text:
            temporary = target.with_name(".saving-" + hashlib.sha256(str(target).encode()).hexdigest()[:12])
            temporary.unlink(missing_ok=True)
            with open(os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as stream:
                stream.write(text)
            temporary.replace(target)
        if old != target or not text:
            old.unlink(missing_ok=True)

    def forget(self, item_id: str) -> None:
        """The item was deleted for good, and what was remembered about it goes with it."""
        self._task_path(item_id).unlink(missing_ok=True)

    # ---- the user's decisions -------------------------------------------------------------------------------
    @staticmethod
    def _decided_lines(text: str) -> list[int]:
        found, inside = [], False
        for index, line in enumerate(text.splitlines()):
            if line.startswith("#"):
                inside = any(word in line.lower() for word in DECIDED)
            elif inside and line.strip():
                found.append(index)
        return found

    def _check_decisions(self, text: str, before: str) -> str:
        """Each decision needs the user's words, unless it was already there (checked then, or written by the user)."""
        old_lines = before.splitlines()
        kept = {old_lines[index].strip() for index in self._decided_lines(before)}
        lines, messages = text.splitlines(), None
        for index in self._decided_lines(text):
            line = lines[index]
            if line.strip() in kept:
                continue
            match = _QUOTE.search(line)
            quote = _plain(next(group for group in match.groups() if group)) if match else ""
            if messages is None:
                messages = self._said()
            said = next((at for words, at in messages if quote and
                         (quote in words if len(quote) >= 6 else quote == words)), None)
            if said is None:
                raise ValueError("A decision needs the user's own words in 「」 at the end, copied exactly from one of their "
                                 "messages (a short one like 「可以」 in full). Not found for: " + line.strip()[:120]
                                 + " — fix the quote, or move it out of this part if they have not decided it.")
            body = _BULLET.match(line)
            day = datetime.fromisoformat(said).astimezone()
            lines[index] = f"- {day.month}/{day.day} " + (body.group(1) if body else line.strip())
        return "\n".join(lines) + "\n" if lines else ""

    def _said(self) -> list[tuple[str, str]]:
        """What the user wrote, newest first."""
        with self.store.transaction() as connection:
            rows = connection.execute(
                "SELECT payload_json,created_at FROM inbox_events WHERE source='user' AND actor_kind='user' "
                "AND kind IN ('user.typed','user.message','user.feedback') ORDER BY rowid DESC").fetchall()
        said = []
        for row in rows:
            payload = json.loads(row["payload_json"])
            words = payload.get("note") if "verdict" in payload else payload.get("text")   # a button's text is the item's title
            words = _plain(_NOTICE.sub("", str(words or "")))
            if words:
                said.append((words, row["created_at"]))
        return said

    # ---- what a session starts with -------------------------------------------------------------------------
    def for_secretary(self) -> str:
        parts = []
        for which in (NOW, ABOUT):
            text = self.read(which)["text"].strip()
            parts.append(f"### {which}.md\n\n" + (text[:SHOWN_CHARS] or "(empty)"))
        return SECRETARY_NOTE + "\n\n".join(parts) + "\n"

    def untidy(self) -> list[str]:
        """Files moved in from older notes that nobody has rewritten yet; a routine check asks the secretary to."""
        return [which for which in LIMITS if any(mark in self.read(which)["text"] for mark in MOVED.values())]

    def take_persona(self) -> None:
        """Once: the persona the user could write in Settings is folded into about-me.md, so there is one account of how
        the user wants things and nothing to disagree with it. A new user's about-me.md starts with the default style."""
        started = self.dir / ".about-me-started"
        if started.exists():
            return
        old = self.dir.parent / "persona.md"
        language = "zh" if current_language() == "zh" else "en"
        taken = old.is_file() and not old.is_symlink()
        source = old.read_text(encoding="utf-8", errors="replace") if taken else DEFAULT_PERSONA[language]
        lines = [line.strip() if line.strip().startswith(("#", "- ")) else "- " + line.strip().lstrip("*- ").strip()
                 for line in source.splitlines() if line.strip()]
        with self._lock:
            have = [line for line in self.read(ABOUT)["text"].splitlines()
                    if line.strip() and line.strip() not in MOVED.values()]
            if taken and not have and len(lines) <= LIMITS[ABOUT] and all(len(line) <= LINE_CHARS for line in lines):
                merged = lines
            elif taken or have:   # two accounts to make one of: the secretary tidies it at the next check
                merged = [MOVED[language], *lines, *have]
            else:
                merged = lines
            self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            self._save(ABOUT, "\n".join(merged) + "\n", None)
            started.touch()
        if taken:
            old.replace(old.with_name("persona.md.merged"))   # kept, not deleted

    def _item_of(self, goal_id: str) -> str | None:
        with self.store.transaction() as connection:
            row = connection.execute("SELECT item_id FROM executions WHERE goal_id=? OR execution_id=?",
                                     (goal_id, goal_id)).fetchone()
        return row[0] if row else None

    def for_task(self, goal_id: str, writable: bool = True) -> str:
        item_id = self._item_of(goal_id)
        if item_id is None:
            return ""
        text = self.read(item_id)["text"].strip()[:SHOWN_CHARS]
        if not writable:   # a session the user started elsewhere: it reports, the secretary keeps the file
            return "What is known about this task (notes, not permission for anything):\n\n" + text if text else ""
        return TASK_NOTE % (text or "(nothing written yet)", TASK_LINES, *_headings(), *_headings())

    def reread_command(self, goal_id: str) -> str | None:
        """For Claude's hook after it compacts a conversation: put the files as they are now back in front of it."""
        if goal_id == "__office__":
            files = [shlex.quote(str(self.path(which))) for which in (NOW, ABOUT)]
        else:
            item_id = self._item_of(goal_id)
            if item_id is None:
                return None
            files = [shlex.quote(str(self.dir / "tasks") + "/") + "*" + shlex.quote(f"({self._mark(item_id)}).md")]
        return "echo 'Your memory files as they are now:'; cat " + " ".join(files) + " 2>/dev/null; true"

    # ---- first use ------------------------------------------------------------------------------------------
    def move_in(self) -> None:
        """Once: what the secretary had noted in the database (a checkpoint nothing read back, personal notes)."""
        if self.dir.exists():
            return
        with self.store.transaction() as connection:
            row = connection.execute("SELECT summary_json FROM secretary_sessions WHERE secretary_id='personal'").fetchone()
            personal = [json.loads(record[0]) for record in connection.execute(
                "SELECT body_json FROM business_records WHERE collection='knowledge' AND archived=0 "
                "AND json_extract(body_json,'$.domain')='personal' ORDER BY updated_at")]
        try:
            noted = json.loads(row[0]) if row and row[0] else {}
        except ValueError:
            noted = {}
        now = []
        for key, value in (noted.items() if isinstance(noted, dict) else ()):
            if key in {"date", "at", "home_published", "today_list"}:   # what the database and the calendar know
                continue
            for text in value if isinstance(value, list) else [value]:
                if isinstance(text, str):
                    now += ["- " + part.strip() for part in re.split(r"(?<=[。；;])", text) if part.strip()]
        about = [f"- {_plain(entry.get('title', ''))}：{_plain(entry.get('content', ''))}" for entry in personal]
        notice = MOVED["zh" if current_language() == "zh" else "en"]
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        for which, lines in ((NOW, now), (ABOUT, about)):
            if lines:
                self._save(which, "\n".join([notice, *lines]) + "\n", None)
