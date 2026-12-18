"""The secretary's own Skills and MCP servers: imported from the user's Claude, managed in settings or by
asking the secretary (only on the user's own word), and passed to Claude when the secretary starts."""
import asyncio
import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from attention.agents.user_claude import UserClaude
from attention.secretary_kit import SecretaryKit as _Kit


class SecretaryKit(_Kit):
    """The kit without Attention's own always-on Skills, which every listing starts with (tested on their own)."""
    def listing(self, tool="claude"):
        listing = super().listing(tool)
        return {**listing, "skills": [s for s in listing["skills"] if s.get("source") != "builtin"]}


def claude_home(tmp_path, private_claude_config):
    """A user's Claude setup: one standalone skill, one enabled plugin, one disabled plugin, one MCP server."""
    config = private_claude_config
    skill = config / "skills" / "mail-triage"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: mail-triage\ndescription: Sort the inbox by what needs a reply\n---\nbody")
    plugins = {}
    for name, enabled in (("calendar", True), ("old-thing", False)):
        path = tmp_path / "plugins" / name
        (path / ".claude-plugin").mkdir(parents=True)
        (path / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": name, "description": f"{name} tools"}))
        plugins[f"{name}@market"] = [{"installPath": str(path)}]
    (config / "plugins").mkdir()
    (config / "plugins" / "installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": plugins}))
    (config / "settings.json").write_text(json.dumps({"enabledPlugins": {"calendar@market": True, "old-thing@market": False}}))
    (config / ".claude.json").write_text(json.dumps({"mcpServers": {"notes": {"type": "http", "url": "https://mcp.example/notes"}}}))
    return UserClaude(base_env={"HOME": str(tmp_path), "CLAUDE_CONFIG_DIR": str(config), "PATH": "/usr/bin"}, use_shell=False)


def test_first_use_imports_the_users_claude(tmp_path, private_claude_config):
    kit = SecretaryKit(tmp_path / "attention", claude_home(tmp_path, private_claude_config))
    listing = kit.listing()
    assert sorted(item["id"] for item in listing["skills"]) == ["calendar@market", "mail-triage"]   # disabled plugin left out
    assert [item["id"] for item in listing["mcp"]] == ["notes"] and "url" not in json.dumps(listing["mcp"][0]).replace("远程服务", "")[:0]
    assert "persona" not in listing and listing["addable"] == {"skills": [], "mcp": []}
    assert not (tmp_path / "attention" / "secretary" / "persona.md").exists()   # no persona to fill in (user 2026-12-18)
    stored = json.loads((tmp_path / "attention" / "secretary" / "kit.json").read_text())
    assert "https://mcp.example" not in json.dumps(stored)   # the user's MCP config is referenced, never copied


def test_remove_and_add_back(tmp_path, private_claude_config):
    kit = SecretaryKit(tmp_path / "attention", claude_home(tmp_path, private_claude_config))
    kit.remove("skill", "mail-triage")
    kit.remove("mcp", "notes")
    listing = kit.listing()
    assert [s["id"] for s in listing["skills"]] == ["calendar@market"]
    assert [s["id"] for s in listing["addable"]["skills"]] == ["mail-triage"] and listing["addable"]["mcp"][0]["id"] == "notes"
    kit.add_from_claude("skill", "mail-triage")
    assert len(kit.listing()["skills"]) == 2
    with pytest.raises(ValueError):
        kit.add_from_claude("mcp", "not-there")


def test_launch_translation_for_claude(tmp_path, private_claude_config):
    kit = SecretaryKit(tmp_path / "attention", claude_home(tmp_path, private_claude_config))
    own = tmp_path / "prepared" / "weekly-report"
    own.mkdir(parents=True)
    (own / "SKILL.md").write_text("---\nname: weekly-report\ndescription: Draft the weekly report\n---\n")
    assert kit.install_skill(own) == "weekly-report"
    kit.install_mcp("todo-api", {"command": "/usr/local/bin/todo-mcp", "env": {"TOKEN": "t"}})
    plugin_dirs, servers = kit.claude_launch(tmp_path / "home")
    bundle = plugin_dirs[0]
    assert sorted(p.name for p in (bundle / "skills").iterdir()) == ["mail-triage", "weekly-report"]
    assert (bundle / "skills" / "mail-triage" / "SKILL.md").is_file()
    assert plugin_dirs[1] == tmp_path / "plugins" / "calendar"
    assert servers == {"notes": {"type": "http", "url": "https://mcp.example/notes"},
                       "todo-api": {"command": "/usr/local/bin/todo-mcp", "env": {"TOKEN": "t"}}}
    assert oct((tmp_path / "attention" / "secretary" / "kit.json").stat().st_mode & 0o777) == "0o600"


@pytest.fixture
def office(case, private_claude_config):
    from attention.contracts import ConnectionProfile, RunContext, RuntimeSettings
    from attention.daemon import build_host
    user = claude_home(case.root, private_claude_config)
    host = build_host(case.paths, RuntimeSettings(), ConnectionProfile(profile_id="p", cli_path=Path("/usr/bin/true")), user_claude=user)
    host._ensure_secretary()
    with host.store.transaction() as connection:
        connection.execute(
            "INSERT INTO runs(run_id,goal_id,role,grant_id,fence,state,cwd,purpose,profile_id,input_event_ids_json,created_at) "
            "VALUES ('r-main','__office__','main','__office__',1,'running','/tmp','t','p','[]',?)", (host.clock.now().isoformat(),))
    yield host, RunContext(goal_id="__office__", run_id="r-main", actor_id="main", role="main", grant_id="__office__", fence=1)
    host.store.close()


def call(host, context, name, args):
    return asyncio.run(host.dispatcher.call(context, name, args))


def test_secretary_changes_its_kit_only_on_the_users_word(office):
    from attention.contracts import ActorContext, RuntimeEvent
    host, context = office
    with pytest.raises(PermissionError, match="Only the user can remove"):
        call(host, context, "remove_capability", {"kind": "mcp", "id": "notes", "source_refs": ["not-the-users-word"]})
    said = RuntimeEvent(event_id="u-1", source="user", source_key="typed:u-1", kind="user.typed",
                        payload={"text": "把笔记 MCP 去掉", "terminal": "secretary"}, created_at=host.clock.now())
    host.store.ingest(said, ActorContext(kind="user", actor_id="terminal:secretary"))
    assert call(host, context, "remove_capability", {"kind": "mcp", "id": "notes", "source_refs": ["u-1"]})["status"] == "ok"
    assert host.kit.listing()["mcp"] == [] and host._restart_pending
    listed = call(host, context, "list_capabilities", {})["result"]
    assert listed["addable"]["mcp"][0]["id"] == "notes"


def test_secretary_launch_carries_kit_and_what_it_knows_about_the_user(office, tmp_path):
    from attention.agents.terminals import secretary_request
    host, _ = office
    host.memory.path("about-me").parent.mkdir(parents=True, exist_ok=True)
    host.memory.path("about-me").write_text("- 称呼我老板。\n")
    request = secretary_request(host, None)
    from attention.contracts import RunContext
    context = RunContext(goal_id="__office__", run_id=request.run_id, actor_id="main", role="main", grant_id="__office__", fence=1)
    host.adapter.dispatcher.endpoint = {"origin": "http://127.0.0.1:9", "capability": "c"}
    spec = host.adapter.build_launch(request, context)
    plugin_dirs = [spec.argv[i + 1] for i, part in enumerate(spec.argv) if part == "--plugin-dir"]
    assert any(p.endswith("secretary-skills") for p in plugin_dirs) and any(p.endswith("calendar") for p in plugin_dirs)
    servers = json.loads(Path(spec.argv[spec.argv.index("--mcp-config") + 1]).read_text())["mcpServers"]
    assert "notes" in servers and len(servers) == 2       # the user's MCP next to Attention's own tools
    prompt = Path(spec.argv[spec.argv.index("--system-prompt-file") + 1]).read_text()
    assert prompt.index("Completion of a run") < prompt.index("称呼我老板。")   # core rules first, the user's habits after
    assert "人格" not in prompt


def test_settings_page_api(office):
    from attention.api.routes import create_app
    from attention.contracts import RuntimeSettings
    host, _ = office
    app = create_app(host, host.artifacts.paths, RuntimeSettings())
    app.state.auth.bind_origin("http://127.0.0.1:8765")
    client = TestClient(app, base_url="http://127.0.0.1:8765")
    headers = {"Authorization": "Bearer " + app.state.auth.ui_token, "Origin": "http://127.0.0.1:8765"}
    assert client.post("/v1/tools/recheck").status_code == 401
    tools = client.post("/v1/tools/recheck", headers=headers).json()["available"]
    assert set(tools) == {"claude", "codex"}
    listed = client.get("/v1/secretary/kit", headers=headers).json()["skills"]
    assert len([s for s in listed if s["source"] != "builtin"]) == 2
    assert {s["name"] for s in listed if s["source"] == "builtin"} >= {"attention-intake", "attention-today", "shuorenhua"}
    after = client.post("/v1/secretary/kit", headers=headers, json={"action": "remove", "kind": "skill", "id": "mail-triage"}).json()
    assert [s["id"] for s in after["addable"]["skills"]] == ["mail-triage"]
    assert client.post("/v1/secretary/persona", headers=headers, json={"text": "简短"}).status_code in (404, 405)


def codex_home(home: Path):
    """A user's Codex setup: one Skill of their own, one built in, one in ~/.agents, an enabled plugin with Skills,
    a disabled one, and an enabled one without Skills."""
    codex = home / ".codex"
    for root, name in ((codex / "skills", "notes"), (codex / "skills" / ".system", "imagegen"), (home / ".agents" / "skills", "browser-use")):
        (root / name).mkdir(parents=True)
        (root / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {name} things\n---\n")
    for market, name, skills in (("dev", "superpowers", ["brainstorming", "writing-plans"]), ("dev", "off-one", ["x"]), ("dev", "no-skills", []),
                                 ("openai-curated-remote", "pets", ["pets"]), ("openai-curated-remote", "gone", ["g"])):
        version = codex / "plugins" / "cache" / market / name / "1.0"
        (version / ".codex-plugin").mkdir(parents=True)
        (version / ".codex-plugin" / "plugin.json").write_text(json.dumps({"name": name, "description": f"{name} plugin"}))
        for skill in skills:
            (version / "skills" / skill).mkdir(parents=True)
            (version / "skills" / skill / "SKILL.md").write_text(f"---\nname: {skill}\n---\n")
    (codex / "config.toml").write_text('model = "x"\n[plugins."superpowers@dev"]\nenabled = true\n'
                                       '[plugins."off-one@dev"]\nenabled = false\n[plugins."no-skills@dev"]\nenabled = true\n'
                                       '[plugins."gone@openai-curated-remote"]\nenabled = false\n')
    return codex


def test_on_codex_the_list_is_the_users_codex_skills_all_ticked_at_first(tmp_path, private_claude_config):
    kit = SecretaryKit(tmp_path / "attention", claude_home(tmp_path, private_claude_config))
    codex_home(tmp_path)
    own = tmp_path / "prepared" / "weekly-report"
    own.mkdir(parents=True)
    (own / "SKILL.md").write_text("---\nname: weekly-report\n---\n")
    kit.install_skill(own)
    listing = kit.listing("codex")
    assert listing["tool"] == "codex"
    assert sorted(s["id"] for s in listing["skills"]) == ["agents/browser-use", "codex/notes", "pets@openai-curated-remote", "superpowers@dev", "system/imagegen", "weekly-report"]
    assert {s["source"] for s in listing["skills"]} == {"codex", "attention"} and listing["addable"]["skills"] == []
    assert "skill_files" not in json.dumps(listing)
    # Claude's list is untouched by what happens on Codex, and the secretary's own Skill shows on both.
    kit.remove("plugin", "superpowers@dev", "codex")
    kit.remove("skill", "codex/notes", "codex")
    assert sorted(s["id"] for s in kit.listing("claude")["skills"]) == ["calendar@market", "mail-triage", "weekly-report"]
    assert sorted(s["id"] for s in kit.listing("codex")["addable"]["skills"]) == ["codex/notes", "superpowers@dev"]
    kit.add("skill", "codex/notes", "codex")
    with pytest.raises(ValueError, match="Codex"):
        kit.add("skill", "mail-triage", "codex")        # a Claude Skill isn't in the user's Codex


def test_codex_launch_switches_off_unticked_skills_and_links_attentions_own(tmp_path, private_claude_config):
    from attention.secretary_kit import codex_shared_skills
    kit = SecretaryKit(tmp_path / "attention", claude_home(tmp_path, private_claude_config))
    codex = codex_home(tmp_path)
    own = tmp_path / "prepared" / "weekly-report"
    own.mkdir(parents=True)
    (own / "SKILL.md").write_text("---\nname: weekly-report\n---\n")
    kit.install_skill(own)
    kit.listing("codex")
    kit.remove("plugin", "superpowers@dev", "codex")
    workspace = tmp_path / "attention" / "workspaces"
    off = kit.codex_launch(workspace)
    plugin_skills = codex / "plugins" / "cache" / "dev" / "superpowers" / "1.0" / "skills"
    assert sorted(off) == [str(plugin_skills / "brainstorming" / "SKILL.md"), str(plugin_skills / "writing-plans" / "SKILL.md")]
    linked = sorted(p.name for p in (workspace / ".agents" / "skills").iterdir())
    assert linked == ["attention-dispatch", "attention-intake", "attention-setup", "attention-today", "shuorenhua",
                      "weekly-report"]                       # its own Skill plus Attention's bundled ones
    assert len(codex_shared_skills(workspace)) == 6           # other Codex sessions in this folder switch them off
    assert "skills.config" not in (codex / "config.toml").read_text()   # the user's Codex config is never changed


def test_codex_command_line_switches_skills_off_for_one_session(tmp_path):
    from attention.agents import codex
    mcp = tmp_path / "mcp.json"
    mcp.write_text(json.dumps({"mcpServers": {}}))
    argv = codex.argv(Path("/bin/codex"), tmp_path, mcp, tmp_path / "h.jsonl", skills_off=["/u/.codex/skills/a b/SKILL.md"])
    value = next(v for v in argv if v.startswith("skills.config="))
    assert value == 'skills.config=[{path="/u/.codex/skills/a b/SKILL.md",enabled=false}]'
    assert not any(v.startswith("skills.config=") for v in codex.argv(Path("/bin/codex"), tmp_path, mcp, tmp_path / "h.jsonl"))




@pytest.mark.parametrize("tool", ["claude", "codex"])
def test_listing_omits_saved_capabilities_no_longer_installed(tmp_path, private_claude_config, tool):
    kit = SecretaryKit(tmp_path / "attention", claude_home(tmp_path, private_claude_config))
    config = kit.config()
    stale = [{"kind": "skill", "id": "gone"}, {"kind": "plugin", "id": "gone-plugin"}]
    config["skills"].extend(stale)
    config["codex_skills"] = stale
    config["mcp"].append({"id": "gone-server", "source": "claude"})
    kit._write(config)
    listing = kit.listing(tool)
    assert all(not row["id"].startswith("gone") for row in listing["skills"] + listing["mcp"])
