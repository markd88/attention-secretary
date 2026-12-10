"""The local event log: times, names, ids and counts only, never content; rotated; never breaks the Host."""
import asyncio
import json

from attention import eventlog
from attention.contracts import ActorContext
from attention.agents.terminals import SECRETARY

from test_secretary_terminal import office, screen, tick, wait_for  # noqa: F401  (fixture)

def lines(folder):
    path = folder / "events.log"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_a_line_keeps_names_and_counts_and_drops_content(tmp_path):
    log = eventlog.EventLog(tmp_path / "logs")
    log.record("inject", key="secretary", events=3, ok=True, text="一句很长的话" * 30, ids=["a", "b"], multi="a\nb")
    (line,) = lines(tmp_path / "logs")
    assert line["event"] == "inject" and line["key"] == "secretary" and line["events"] == 3 and line["ok"] is True
    assert line["text"] == {"chars": 180} and line["ids"] == {"count": 2} and line["multi"] == {"chars": 3}
    assert isinstance(line["t"], float)


def test_the_log_rotates_and_a_log_that_cannot_be_written_is_skipped(tmp_path, monkeypatch):
    monkeypatch.setattr(eventlog, "MAX_BYTES", 2000)
    log = eventlog.EventLog(tmp_path / "logs")
    for i in range(200):
        log.record("tick", n=i)
    log.close()
    names = sorted(p.name for p in (tmp_path / "logs").iterdir())
    assert names[0] == "events.log" and "events.log.1" in names and len(names) <= 1 + eventlog.BACKUPS
    blocked = tmp_path / "file"
    blocked.write_text("")
    eventlog.EventLog(blocked / "logs").record("tick")      # parent is a file: no log, no error
    eventlog.NULL.record("tick")


def test_the_host_logs_what_happened_to_a_message_without_its_words(office, case):
    host, clock = office
    host.terminals.typing_grace = 5.0
    tick(host)
    assert wait_for(lambda: "READY" in screen(host) and host.terminals.can_inject(SECRETARY), host)
    terminal = host.terminals.get(SECRETARY)
    terminal.last_user_input = __import__("time").time()          # the user just typed: the Host holds back
    assert not host.terminals.can_inject(SECRETARY)
    assert not host.terminals.can_inject(SECRETARY)
    terminal.last_user_input = 0
    assert host.terminals.can_inject(SECRETARY)
    asyncio.run(host.terminals.inject(SECRETARY, "秘密的内容 secret words"))
    assert wait_for(lambda: host.terminals.get(SECRETARY).idle, host)
    host.terminals.close_now()
    folder = case.paths.root_dir / "logs"
    raw = (folder / "events.log").read_text()
    assert "秘密" not in raw and "secret words" not in raw
    events = [line["event"] for line in lines(folder)]
    assert "host_start" in events and "terminal_open" in events
    held = [line for line in lines(folder) if line["event"] == "terminal_hold"]
    assert [line["reason"] for line in held if line["key"] == SECRETARY].count("typing") == 1   # once per change
    assert any(line["event"] == "terminal_ready" for line in lines(folder))
    assert "inject" in events and "turn_start" in events and "turn_end" in events and "terminal_exit" in events
    inject = next(line for line in lines(folder) if line["event"] == "inject")
    assert inject["chars"] == len("秘密的内容 secret words")


def test_queued_messages_are_logged_without_their_text(office, case):
    from datetime import datetime, timezone
    from uuid import uuid4
    from attention.contracts import RuntimeEvent
    host, clock = office
    ident = str(uuid4())
    host.store.ingest(RuntimeEvent(event_id=ident, source="host", source_key="t:" + ident, kind="secretary.handoff",
                                   goal_id="__office__", payload={"text": "私密内容"}, created_at=datetime.now(timezone.utc)),
                      ActorContext(kind="host", actor_id="secretary"))
    folder = case.paths.root_dir / "logs"
    raw = (folder / "events.log").read_text()
    assert "私密" not in raw
    queued = [line for line in lines(folder) if line["event"] == "event_queued"]
    assert queued and queued[-1]["kind"] == "secretary.handoff" and queued[-1]["event_id"] == ident
    assert all(len(line["time"]) == len("12-10 08:16:23.470") for line in lines(folder))
