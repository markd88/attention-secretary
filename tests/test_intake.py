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
