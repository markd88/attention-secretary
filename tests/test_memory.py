"""User 2026-12-16: the secretary's memory can't live only in its own conversation, or switching from Claude to Codex
loses it. It goes in short files every tool reads; what the user decided is checked against their own words."""
from datetime import timedelta
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from attention.business.deletion import delete_item
from attention.contracts import ActorContext, RunRequest, RuntimeEvent
from attention.goals.secretary import EXECUTION_ACTIONS
from attention.runtime.store import encode
from test_progress_requests import USER, fixture


@pytest.fixture
def task(case):
    host, item, ident, sec, worker, terminal = fixture(case)
    # The Host started like a new install, so about-me.md holds the default style; most tests want empty files.
    assert host.memory.read("about-me")["text"].startswith("- 说话简短")
    host.memory.path("about-me").unlink(); (host.memory.dir / ".about-me-started").unlink()
    yield host, item["id"], ident, sec, worker
    host.terminals.terminals.clear(); host.store.close()


def say(host, text, kind="user.typed", source="user", actor=None):
    ident = f"said-{abs(hash(text))}"
    host.store.ingest(RuntimeEvent(event_id=ident, source=source, source_key=ident, kind=kind, payload={"text": text},
                                   created_at=host.clock.now()),
                      actor or ActorContext(kind="user", actor_id="terminal:secretary"))


def day(host):
    at = host.clock.now().astimezone()
    return f"{at.month}/{at.day}"


# ---- the files -----------------------------------------------------------------------------------------------
def test_what_is_going_on_is_a_private_file_anyone_can_read(task, case):
    host, item, ident, sec, worker = task
    host._write_memory(sec, "- 会议笔记你自己在推进，别催\n")
    path = case.paths.root_dir / "secretary" / "memory" / "now.md"
    assert path.read_text() == "- 会议笔记你自己在推进，别催\n"
    assert path.stat().st_mode & 0o777 == 0o600
    assert host._read_memory(sec)["text"] == path.read_text()


@pytest.mark.parametrize("file,limit", [("now", 20), ("about-me", 30)])
def test_over_the_limit_is_refused_and_the_old_text_stays(task, file, limit):
    host, item, ident, sec, worker = task
    first = host._write_memory(sec, "\n".join(f"- {n}" for n in range(limit)), file=file)
    with pytest.raises(ValueError, match=f"at most {limit}"):
        host._write_memory(sec, "\n".join(f"- {n}" for n in range(limit + 1)), first["version"], file)
    with pytest.raises(ValueError, match="characters"):
        host._write_memory(sec, "- " + "长" * 130, first["version"], file)
    assert host._read_memory(sec, file)["text"] == first["text"]


def test_the_users_edit_is_never_overwritten_by_an_older_copy(task):
    host, item, ident, sec, worker = task
    seen = host._write_memory(sec, "- 等 学校 回复\n")
    host.memory.path("now").write_text("- 等 学校 回复，我来催\n")
    for version in (seen["version"], ""):
        with pytest.raises(ValueError, match="我来催"):
            host._write_memory(sec, "- 12/21 催 学校\n", version)
    assert host.memory.read("now")["text"] == "- 等 学校 回复，我来催\n"
    host._write_memory(sec, "- 用户自己催 学校\n", host._read_memory(sec)["version"])


def test_a_symlink_is_neither_followed_nor_written_through(task, tmp_path):
    host, item, ident, sec, worker = task
    outside = tmp_path / "outside.md"
    outside.write_text("private")
    host.memory.dir.mkdir(parents=True, exist_ok=True)
    host.memory.path("now").symlink_to(outside)
    assert host.memory.read("now")["text"] == ""
    host._write_memory(sec, "- x\n")
    assert outside.read_text() == "private"


def test_only_known_files_and_items(task):
    host, item, ident, sec, worker = task
    for file in ("../kit", "persona", "/etc/passwd"):
        with pytest.raises((ValueError, KeyError)):
            host._write_memory(sec, "- x", file=file)


# ---- one file for each item ----------------------------------------------------------------------------------
def test_a_task_session_only_has_its_own_items_file(task):
    host, item, ident, sec, worker = task
    host._write_memory(sec, "- 别催\n")
    host._write_memory(worker, "## 查到的\n- 英文课用 Qwen 最好\n", file="now")
    assert host.memory.read("now")["text"] == "- 别催\n"
    assert host._read_memory(sec, item)["text"] == "# Work\n## 查到的\n- 英文课用 Qwen 最好\n"
    assert host._get_item(sec, item)["memory"]["text"].endswith("Qwen 最好\n")


def test_a_decision_needs_the_users_own_words_and_gets_their_date(task):
    host, item, ident, sec, worker = task
    say(host, "那先用 Tactiq 吧，\nChatGPT 要管理员开")
    saved = host._write_memory(worker, "## 你定的\n- 先用 Tactiq，ChatGPT 会议功能要管理员开「先用 Tactiq 吧， ChatGPT 要管理员开」\n")
    assert f"- {day(host)} 先用 Tactiq" in saved["text"]
    for line in ("- 以后都用本地模型", "- 以后都用本地模型「以后都用本地模型」", "- 以后都用本地模型「吧」"):
        with pytest.raises(ValueError, match="own words"):
            host._write_memory(worker, saved["text"] + line + "\n", saved["version"])
    assert host._read_memory(worker)["text"] == saved["text"]


def test_a_short_yes_counts_only_as_the_whole_message(task):
    host, item, ident, sec, worker = task
    say(host, "可以先不管它吗")
    with pytest.raises(ValueError):
        host._write_memory(worker, "## 你定的\n- 用 Qwen「可以」\n")
    say(host, "可以")
    assert "用 Qwen" in host._write_memory(worker, "## 你定的\n- 用 Qwen「可以」\n")["text"]


def test_background_notices_and_the_secretarys_words_are_not_the_users(task):
    host, item, ident, sec, worker = task
    say(host, "<task-notification><summary>改用本地录音方案</summary></task-notification>")
    say(host, "我建议改用网页录音方案", kind="execution.progress", source="host", actor=ActorContext(kind="host", actor_id="h"))
    for words in ("改用本地录音方案", "我建议改用网页录音方案"):
        with pytest.raises(ValueError, match="own words"):
            host._write_memory(worker, f"## 你定的\n- 换方案「{words}」\n")


def test_lines_already_decided_or_written_by_the_user_need_no_new_proof(task):
    host, item, ident, sec, worker = task
    path = host.memory._task_path(item, "Work")
    path.parent.mkdir(parents=True)
    path.write_text("# Work\n## 你定的\n- 不录别人的声音\n")
    now = host._read_memory(worker)
    saved = host._write_memory(worker, now["text"] + "## 查到的\n- 10 秒试录正常\n", now["version"])
    assert "不录别人的声音" in saved["text"] and "10 秒" in saved["text"]


def test_an_items_file_has_only_its_two_parts(task):
    host, item, ident, sec, worker = task
    for text in ("---\nname: x\n---\n- a\n", "## 状态\n- 跑通了\n", "- 没有小标题\n", "## 查到的\n段落不是要点\n"):
        with pytest.raises(ValueError, match="parts|point"):
            host._write_memory(worker, text)
    path = host.memory._task_path(item, "Work")
    path.parent.mkdir(parents=True)
    path.write_text("# Work\n用户自己写的一段话\n")
    now = host._read_memory(worker)
    host._write_memory(worker, now["text"] + "## 查到的\n- 一条\n", now["version"])


def test_renaming_the_item_renames_its_file_and_keeps_the_text(task):
    host, item, ident, sec, worker = task
    saved = host._write_memory(worker, "## 查到的\n- a\n")
    record = host.ledger.item(item)
    with host.store.transaction() as db:
        ref = db.execute("SELECT event_id FROM inbox_events WHERE source='user' LIMIT 1").fetchone()[0]
    host.ledger.update_item(item, {"title": "会议/笔记: 工具"}, record["revision"], USER, [ref])
    assert host._read_memory(worker) == {k: saved[k] for k in ("text", "version")}
    host._write_memory(worker, "## 查到的\n- b\n", saved["version"])
    files = list((host.memory.dir / "tasks").iterdir())
    assert len(files) == 1 and files[0].name.startswith("会议 笔记 工具 (")


def test_deleting_the_item_for_good_deletes_its_file(task):
    host, item, ident, sec, worker = task
    host._write_memory(worker, "## 查到的\n- a\n")
    delete_item(host, item, host.ledger.item(item)["revision"], USER)
    assert list((host.memory.dir / "tasks").iterdir()) == []


# ---- who may, and when ---------------------------------------------------------------------------------------
def test_a_tool_switch_handoff_may_read_but_not_write(task):
    host, item, ident, sec, worker = task
    host._set_secretary_tool("claude"); host._set_secretary_tool("codex")
    with host.store.transaction() as db:
        db.execute("UPDATE inbox_events SET state='claimed',claimed_by='sec-run' WHERE kind='secretary.handoff'")
    host._ensure_secretary()
    assert host.policy.check(sec, "read_memory", {}).verdict == "allow"
    assert host.policy.check(sec, "write_memory", {}).verdict == "deny"


def test_a_task_from_before_this_version_gets_the_new_tools(task):
    host, item, ident, sec, worker = task
    with host.store.transaction() as db:
        db.execute("UPDATE task_grants SET scope_json=? WHERE grant_id=?",
                   (encode({"actions": sorted(EXECUTION_ACTIONS - {"read_memory", "write_memory"}), "read_roots": ["/tmp/x"]}), ident))
        assert host.policy.check(worker, "write_memory", {}).verdict == "deny"
        host._renew_actions(db, ident)
        scope = json.loads(db.execute("SELECT scope_json FROM task_grants WHERE grant_id=?", (ident,)).fetchone()[0])
    assert host.policy.check(worker, "write_memory", {}).verdict == "allow" and scope["read_roots"] == ["/tmp/x"]


# ---- handed to every tool ------------------------------------------------------------------------------------
def test_the_secretary_starts_with_both_files_and_a_task_with_its_own(task):
    host, item, ident, sec, worker = task
    host._write_memory(sec, "- 会议笔记别催\n")
    host._write_memory(sec, "- 回复要短\n", file="about-me")
    host._write_memory(worker, "## 查到的\n- Qwen 最好\n")
    secretary, executor = host.memory.for_secretary(), host.memory.for_task(ident)
    assert "会议笔记别催" in secretary and "回复要短" in secretary and "Qwen" not in secretary
    assert "Qwen 最好" in executor and "别催" not in executor and "write_memory" in executor
    linked = host.memory.for_task(ident, writable=False)   # no writing tool there, so it isn't told to write
    assert "Qwen 最好" in linked and "write_memory" not in linked


def test_after_compaction_the_files_come_back_as_they_are_now(task):
    host, item, ident, sec, worker = task
    host._write_memory(worker, "## 查到的\n- 旧\n")
    secretary, executor = host.memory.reread_command("__office__"), host.memory.reread_command(ident)
    run = lambda command: subprocess.run(["/bin/sh", "-c", command], capture_output=True, text=True)
    assert run(secretary).returncode == 0
    host._write_memory(sec, "- 12/21 催\n")
    host._write_memory(worker, "## 查到的\n- 新\n", host._read_memory(worker)["version"])
    assert "12/21 催" in run(secretary).stdout and "- 新" in run(executor).stdout
    assert "新" not in run(secretary).stdout


# ---- first use -----------------------------------------------------------------------------------------------
def test_a_new_user_starts_from_the_default_style_once(task):
    host, item, ident, sec, worker = task
    from attention.i18n import DEFAULT_PERSONA
    host.memory.take_persona()
    about = host.memory.read("about-me")["text"]
    first = DEFAULT_PERSONA["zh"].splitlines()[0]
    assert about.startswith("- " + first) and host.memory.untidy() == []
    host.memory.write("about-me", "- 讲详细点\n", host.memory.read("about-me")["version"])   # the user's words replace it
    host.memory.take_persona()
    assert host.memory.read("about-me")["text"] == "- 讲详细点\n"


def test_an_older_persona_becomes_part_of_about_me_and_is_kept_aside(task):
    host, item, ident, sec, worker = task
    old = host.memory.dir.parent / "persona.md"
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_text("称呼我老板。\n\n- 不要客套\n")
    host.memory.take_persona()
    assert host.memory.read("about-me")["text"] == "- 称呼我老板。\n- 不要客套\n" and host.memory.untidy() == []
    assert not old.exists() and old.with_name("persona.md.merged").read_text() == "称呼我老板。\n\n- 不要客套\n"


def test_an_older_persona_and_learned_habits_are_tidied_into_one(task):
    host, item, ident, sec, worker = task
    host.memory.path("about-me").parent.mkdir(parents=True, exist_ok=True)
    host.memory.path("about-me").write_text("- 先说结果再说原因\n")
    (host.memory.dir.parent / "persona.md").write_text("说话简短\n")
    host.memory.take_persona()
    about = host.memory.read("about-me")["text"]
    assert about.splitlines()[1:] == ["- 说话简短", "- 先说结果再说原因"] and host.memory.untidy() == ["about-me"]


def test_older_notes_move_in_once(case, task):
    host, item, ident, sec, worker = task
    import shutil
    shutil.rmtree(host.memory.dir, ignore_errors=True)
    with host.store.transaction() as db:
        db.execute("UPDATE secretary_sessions SET summary_json=?", (encode(
            {"date": "2026-12-16", "home_published": ["a"], "notes": "会议笔记由用户自己推进。草稿待看", "waiting": "等 学校"}),))
        ref = db.execute("SELECT event_id FROM inbox_events LIMIT 1").fetchone()[0]
    host.ledger.save_knowledge("文案", "一句话", "personal", [ref], USER)
    host.ledger.save_knowledge("调研", "别搬", "research", [ref], USER)
    host.memory.move_in()
    now, about = host.memory.read("now")["text"], host.memory.read("about-me")["text"]
    assert "- 会议笔记由用户自己推进。\n- 草稿待看\n- 等 学校\n" in now and "2026-12-16" not in now
    assert "- 文案：一句话" in about and "别搬" not in about
    assert host.memory.untidy() == ["now", "about-me"]
    host.memory.path("now").write_text("- 用户改的\n"); host.memory.path("about-me").write_text("- 一句话\n")
    assert host.memory.untidy() == []
    host.memory.move_in()
    assert host.memory.read("now")["text"] == "- 用户改的\n"
