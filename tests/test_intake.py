"""Adding an item needs the user's yes to a draft (the attention-intake Skill); the Host enforces the citation."""
from pathlib import Path

import pytest

from attention.contracts import ActorContext, RuntimeEvent
from test_secretary_kit import call, office  # noqa: F401  (fixture)


def said(host, ident, text):
    event = RuntimeEvent(event_id=ident, source="user", source_key="typed:" + ident, kind="user.typed",
                         payload={"text": text, "terminal": "secretary"}, created_at=host.clock.now())
    host.store.ingest(event, ActorContext(kind="user", actor_id="terminal:secretary"))


def test_an_item_is_added_only_with_the_users_approval(office):
    host, context = office
    said(host, "u-1", "帮我记一下：准备 Attention 开源")
    fields = {"title": "准备 Attention 开源", "summary": "做完是指：GitHub 公开仓库、README、可下载的 DMG",
              "next_action": "列出开源前要清理的内容",
              "deadline": {"kind": "fixed", "on": "2026-12-20", "strength": "hard"}}
    with pytest.raises(PermissionError, match="attention-intake.*confirmed_by"):
        call(host, context, "create_item", {"fields": fields, "source_refs": ["u-1"], "confirmed_by": "made-up"})
    missing = call(host, context, "create_item", {"fields": fields, "source_refs": ["u-1"]})
    assert missing["status"] != "ok" and "confirmed_by" in str(missing)   # a required argument
    said(host, "u-2", "可以，就这样记")
    added = call(host, context, "create_item", {"fields": fields, "source_refs": ["u-1"], "confirmed_by": "u-2"})
    assert added["status"] == "ok", added
    item = added["result"]
    assert item["deadline"]["strength"] == "hard"                      # the date the user approved, as they gave it


def test_the_main_rules_point_at_attentions_skills():
    rules = (Path(__file__).resolve().parents[1] / "src/attention/resources/secretary.md").read_text()
    for skill in ("attention-intake", "attention-today", "attention-dispatch", "attention-setup"):
        assert skill in rules
    assert "Do not ask permission for ordinary note-taking" not in rules


def test_the_secretary_can_read_the_users_typed_approval_and_find_its_id(office):
    """The approving "可以" is typed in the secretary's terminal; read_input must find it, and "latest" gives its ID."""
    host, context = office
    said(host, "u-1", "帮我记一下：准备 Attention 开源")
    said(host, "u-2", "可以")
    assert call(host, context, "read_input", {"event_id": "u-2"})["result"]["text"] == "可以"
    latest = call(host, context, "read_input", {"event_id": "latest"})["result"]
    assert latest["event_id"] == "u-2" and latest["text"] == "可以"


def test_a_new_line_is_added_on_the_users_yes_and_items_go_under_it(office):
    host, context = office
    said(host, "u-1", "帮我记一下：准备 Attention 开源")
    with pytest.raises(PermissionError):
        call(host, context, "create_line", {"title": "创业", "confirmed_by": "made-up"})
    said(host, "u-2", "可以，新建创业这条线")
    line = call(host, context, "create_line", {"title": "创业", "confirmed_by": "u-2"})["result"]
    again = call(host, context, "create_line", {"title": " 创业 ", "confirmed_by": "u-2"})["result"]
    assert again["id"] == line["id"] and again["existing"]           # no duplicate line
    added = call(host, context, "create_item", {"fields": {"title": "准备 Attention 开源", "project_id": line["id"]},
                                                "source_refs": ["u-1"], "confirmed_by": "u-2"})
    assert added["status"] == "ok" and added["result"]["project_id"] == line["id"]
    overview = call(host, context, "get_overview", {})["result"]
    assert [entry["title"] for entry in overview["lines"]] == ["创业"]


def test_an_item_can_only_belong_to_an_existing_line(office):
    host, context = office
    said(host, "u-1", "可以")
    with pytest.raises(ValueError, match="Unknown line"):
        call(host, context, "create_item", {"fields": {"title": "交报销", "project_id": "no-such-line"},
                                            "source_refs": [], "confirmed_by": "u-1"})


def test_the_intake_skill_asks_for_the_line_and_the_deadline():
    skill = (Path(__file__).resolve().parents[1] / "src/attention/resources/plugins/attention/skills/attention-intake/SKILL.md").read_text()
    assert "the line" in skill and "the deadline" in skill and "create_line" in skill


def test_asked_to_delete_an_item_the_secretary_points_to_the_remove_menu():
    """The secretary cannot delete an item; when asked, it tells the user where to remove it and does not cancel it
    first (a cancelled item leaves the list, so the user could no longer reach Remove)."""
    rules = (Path(__file__).resolve().parents[1] / "src/attention/resources/secretary.md").read_text()
    assert "asks you to delete or remove an item" in rules
    assert "「⋯」" in rules and "「移除」" in rules
    assert "Do not set it to cancelled first" in rules


def test_the_secretary_ends_with_one_open_next_step_question_not_yes_no_proposals():
    """User feedback 2026-12-07: after closing one item it asked "Should I also close X?" about two others.
    Bringing up outdated items is fine; ask about them in one open what-next question, not item by item."""
    rules = (Path(__file__).resolve().parents[1] / "src/attention/resources/secretary.md").read_text()
    assert "End a reply with at most one question" in rules
    assert "接下来想先推进哪件？" in rules
    assert "not yes/no proposals" in rules
    assert "Bringing up other items" in rules and "rather than asking item by item" in rules
    assert "whether to ask about outdated items" not in rules
