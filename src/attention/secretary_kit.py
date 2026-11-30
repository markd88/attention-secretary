"""The secretary's own Skills, MCP servers and persona, kept by Attention independent of any one agent harness.

Stored under <root>/secretary/: `kit.json` lists what the secretary uses, `persona.md` is the user's instructions to it
(the harness-neutral equivalent of CLAUDE.md / AGENTS.md), `skills/` and the `mcp` entries in kit.json hold things
the secretary installed itself. Items from the user's own Claude setup are referenced by name and read fresh at each
launch, so nothing from it (MCP tokens included) is copied into Attention.

Skills follow the secretary's tool: on Claude Code it uses the Skills and plugins ticked from the user's Claude, on
Codex those ticked from the user's Codex (`codex_skills` in kit.json); Skills the secretary installed itself work on
both. MCP servers and the persona are shared.

At launch the kit is translated for the harness. Claude Code: standalone skills become one generated plugin, plugins
are passed as plugin directories. Codex reads the user's own Skills by itself, so Attention switches off the unticked
ones for this one session (`skills.config`) and links its own into the working folder's `.agents/skills`; the user's
~/.codex is never changed. MCP servers are merged with Attention's own, the persona is appended to the secretary's
prompt. Attention's core rules always come first and the persona cannot override them.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil

from attention.i18n import DEFAULT_PERSONA as PERSONAS, current as current_language, tr

DEFAULT_PERSONA = PERSONAS["zh"]
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@:-]{0,99}$")
# Attention's predecessor kept plans in its own file; its Skill would write there instead of to Attention's list.


def _frontmatter(path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8")[:4000]
    except OSError:
        return {}
    if not text.startswith("---"):
        return {}
    block = text.split("---", 2)[1] if text.count("---") >= 2 else ""
    found = {}
    for line in block.splitlines():
        key, _, value = line.partition(":")
        if key.strip() in {"name", "description"} and value.strip():
            found[key.strip()] = value.strip().strip("\"'")
    return found


def _first_line(text: str, limit=140) -> str:
    line = " ".join((text or "").split())
    return line[:limit] + ("…" if len(line) > limit else "")


class SecretaryKit:
    def __init__(self, root: Path, user_claude):
        self.dir = Path(root) / "secretary"
        self.user = user_claude

    # ---- storage --------------------------------------------------------------------------------------------
    @property
    def _config_path(self) -> Path:
        return self.dir / "kit.json"

    def _read(self) -> dict | None:
        try:
            return json.loads(self._config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _write(self, config: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = self._config_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(temporary, 0o600)  # secretary-installed MCP entries may carry tokens
        temporary.replace(self._config_path)

    def config(self) -> dict:
        """The kit; on first use it starts with everything from the user's Claude and a default persona."""
        config = self._read()
        if config is None:
            available = self.available()
            config = {"version": 1, "skills": [{"kind": s["kind"], "id": s["id"]} for s in available["skills"]],
                      "mcp": [{"id": m["id"], "source": "claude"} for m in available["mcp"]]}
            self._write(config)
            if not self.persona_path.exists():
                self.set_persona(PERSONAS[current_language()])
        return config

    @property
    def persona_path(self) -> Path:
        return self.dir / "persona.md"

    def persona(self) -> str:
        try:
            return self.persona_path.read_text(encoding="utf-8")
        except OSError:
            return ""

    def set_persona(self, text: str) -> None:
        if len(text.encode("utf-8")) > 20000:
            raise ValueError(tr("秘书人格太长了，请控制在 2 万字节以内"))
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.persona_path.write_text(text, encoding="utf-8")

    # ---- what the user's own Claude has ----------------------------------------------------------------------
    def _claude_skills(self) -> dict:
        found = {}
        root = self.user.config_dir() / "skills"
        if root.is_dir():
            for folder in sorted(root.iterdir()):
                skill = folder / "SKILL.md"
                if folder.is_dir() and skill.is_file():
                    meta = _frontmatter(skill)
                    found[folder.name] = {"kind": "skill", "id": folder.name, "name": meta.get("name", folder.name),
                                          "description": _first_line(meta.get("description", "")), "path": str(folder), "source": "claude"}
        return found

    def _claude_plugins(self) -> dict:
        config = self.user.config_dir()
        try:
            installed = json.loads((config / "plugins" / "installed_plugins.json").read_text(encoding="utf-8")).get("plugins", {})
        except (OSError, ValueError, AttributeError):
            installed = {}
        enabled = {}
        for name in ("settings.json", "settings.local.json"):
            try:
                enabled.update(json.loads((config / name).read_text(encoding="utf-8")).get("enabledPlugins") or {})
            except (OSError, ValueError, AttributeError):
                pass
        found = {}
        for ident, entries in installed.items():
            entry = (entries[0] if isinstance(entries, list) and entries else entries) or {}
            path = Path(entry.get("installPath", "")) if isinstance(entry, dict) else Path()
            if not enabled.get(ident) or not (path / ".claude-plugin" / "plugin.json").is_file():
                continue
            try:
                meta = json.loads((path / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                meta = {}
            found[ident] = {"kind": "plugin", "id": ident, "name": meta.get("name") or ident.split("@")[0],
                            "description": _first_line(meta.get("description", "")), "path": str(path), "source": "claude"}
        return found

    def _claude_mcp(self) -> dict:
        """User-scope MCP servers from the user's Claude (~/.claude.json, or .claude.json inside CLAUDE_CONFIG_DIR)."""
        config_dir = self.user.config_dir()
        default = config_dir == Path(self.user.environment().get("HOME") or Path.home()) / ".claude"
        path = config_dir.parent / ".claude.json" if default else config_dir / ".claude.json"
        try:
            servers = json.loads(path.read_text(encoding="utf-8")).get("mcpServers") or {}
        except (OSError, ValueError, AttributeError):
            servers = {}
        return {name: {"id": name, "name": name, "config": value, "source": "claude",
                       "description": _describe_mcp(value)} for name, value in servers.items() if isinstance(value, dict)}

    def available(self) -> dict:
        """Everything in the user's Claude that the secretary could use."""
        return {"skills": list(self._claude_skills().values()) + list(self._claude_plugins().values()),
                "mcp": list(self._claude_mcp().values())}

    # ---- what the user's own Codex has ----------------------------------------------------------------------
    def _codex_home(self) -> Path:
        environment = self.user.environment()
        return Path(environment.get("CODEX_HOME") or Path(environment.get("HOME") or Path.home()) / ".codex")

    def _codex_skills(self) -> dict:
        """Standalone Skills Codex loads for the user: ~/.codex/skills, its built-in ones, and ~/.agents/skills."""
        home = Path(self.user.environment().get("HOME") or Path.home())
        codex = self._codex_home()
        found = {}
        for prefix, root in (("codex", codex / "skills"), ("system", codex / "skills" / ".system"),
                             ("agents", home / ".agents" / "skills")):
            if not root.is_dir():
                continue
            for folder in sorted(root.iterdir()):
                skill = folder / "SKILL.md"
                if folder.name.startswith(".") or not skill.is_file():
                    continue
                meta = _frontmatter(skill)
                ident = f"{prefix}/{folder.name}"
                found[ident] = {"kind": "skill", "id": ident, "name": meta.get("name", folder.name),
                                "description": _first_line(meta.get("description", "")), "path": str(folder),
                                "source": "codex", "skill_files": [str(skill)]}
        return found

    def _codex_plugins(self) -> dict:
        """Plugins enabled in the user's ~/.codex/config.toml that bring Skills (cached under plugins/cache)."""
        import tomllib
        codex = self._codex_home()
        try:
            plugins = tomllib.loads((codex / "config.toml").read_text(encoding="utf-8")).get("plugins") or {}
        except (OSError, ValueError):
            plugins = {}
        enabled = {ident for ident, entry in plugins.items() if isinstance(entry, dict) and entry.get("enabled") is True}
        # Plugins installed through the user's OpenAI account live only in the cache; Codex loads them unless the
        # config switches one off.
        remote = codex / "plugins" / "cache" / REMOTE_PLUGINS
        if remote.is_dir():
            enabled |= {f"{p.name}@{REMOTE_PLUGINS}" for p in remote.iterdir() if p.is_dir()
                        and (plugins.get(f"{p.name}@{REMOTE_PLUGINS}") or {}).get("enabled") is not False}
        found = {}
        for ident in sorted(enabled):
            if "@" not in ident:
                continue
            name, _, market = ident.partition("@")
            base = codex / "plugins" / "cache" / market / name
            versions = sorted((v for v in base.iterdir() if (v / ".codex-plugin" / "plugin.json").is_file()),
                              key=lambda v: v.stat().st_mtime) if base.is_dir() else []
            files = sorted(str(f) for version in versions for f in version.glob("skills/*/SKILL.md"))
            if not files:
                continue  # no Skills in it: nothing to choose here
            try:
                meta = json.loads((versions[-1] / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                meta = {}
            found[ident] = {"kind": "plugin", "id": ident, "name": meta.get("name") or name,
                            "description": _first_line(meta.get("description", "")), "path": str(versions[-1]),
                            "source": "codex", "skill_files": files}
        return found

    def _pools(self, tool: str) -> dict:
        if tool == "codex":
            return {"skill": self._codex_skills(), "plugin": self._codex_plugins()}
        return {"skill": self._claude_skills(), "plugin": self._claude_plugins()}

    def _tool_entries(self, config: dict, tool: str, pools: dict | None = None) -> list:
        """The ticked Skills and plugins from the tool's own setup. Codex's list starts with everything ticked, the
        first time the secretary uses Codex (that is what Codex itself would load)."""
        if tool != "codex":
            return [e for e in config["skills"] if e.get("source") != "attention"]
        if "codex_skills" not in config:
            pools = pools or self._pools("codex")
            config["codex_skills"] = [{"kind": item["kind"], "id": item["id"]}
                                      for pool in (pools["skill"], pools["plugin"]) for item in pool.values()]
            self._write(config)
        return config["codex_skills"]

    # ---- what the secretary uses -----------------------------------------------------------------------------
    def _own_skills(self) -> dict:
        root = self.dir / "skills"
        found = {}
        if root.is_dir():
            for folder in sorted(root.iterdir()):
                if (folder / "SKILL.md").is_file():
                    meta = _frontmatter(folder / "SKILL.md")
                    found[folder.name] = {"kind": "skill", "id": folder.name, "name": meta.get("name", folder.name),
                                          "description": _first_line(meta.get("description", "")), "path": str(folder), "source": "attention"}
        return found

    def listing(self, tool: str = "claude") -> dict:
        config = self.config()
        pools, own = self._pools(tool), self._own_skills()
        claude_mcp = self._claude_mcp()
        missing = tr("在你的 Codex 里找不到了") if tool == "codex" else tr("在你的 Claude 里找不到了")
        public = lambda item: {k: v for k, v in item.items() if k != "skill_files"}
        used_skills, used_mcp = [], []
        theirs = self._tool_entries(config, tool, pools)
        for entry in [e for e in config["skills"] if e.get("source") == "attention"] + theirs:
            pool = own if entry.get("source") == "attention" else pools.get(entry["kind"], {})
            item = pool.get(entry["id"])
            used_skills.append(public(item) if item else {**entry, "name": entry["id"], "description": missing, "missing": True})
        for entry in config["mcp"]:
            if entry.get("source") == "attention":
                used_mcp.append({"id": entry["id"], "name": entry["id"], "source": "attention", "description": _describe_mcp(entry.get("config", {}))})
            else:
                item = claude_mcp.get(entry["id"])
                used_mcp.append({k: v for k, v in item.items() if k != "config"} if item else
                                {"id": entry["id"], "name": entry["id"], "description": tr("在你的 Claude 里找不到了"), "missing": True})
        taken_skills = {(e["kind"], e["id"]) for e in theirs}
        taken_mcp = {e["id"] for e in config["mcp"]}
        return {
            "tool": tool, "skills": _bundled_listing() + used_skills, "mcp": used_mcp, "persona": self.persona(),
            "addable": {"skills": [public(s) for s in list(pools["skill"].values()) + list(pools["plugin"].values())
                                   if (s["kind"], s["id"]) not in taken_skills],
                        "mcp": [{k: v for k, v in m.items() if k != "config"} for m in claude_mcp.values() if m["id"] not in taken_mcp]},
        }

    def add(self, kind: str, ident: str, tool: str = "claude") -> None:
        """Tick a Skill, plugin or MCP server from the user's own setup (Skills from the secretary's tool)."""
        config = self.config()
        if kind == "mcp":
            if ident not in self._claude_mcp():
                raise ValueError(tr("你的 Claude 里没有这个 MCP"))
            if not any(e["id"] == ident for e in config["mcp"]):
                config["mcp"].append({"id": ident, "source": "claude"})
        else:
            pools = self._pools(tool)
            if ident not in pools.get(kind, {}):
                raise ValueError(tr("你的 Codex 里没有这个 Skill") if tool == "codex" else tr("你的 Claude 里没有这个 Skill"))
            entries = self._tool_entries(config, tool, pools)
            if not any(e["kind"] == kind and e["id"] == ident for e in entries):
                entries.append({"kind": kind, "id": ident})
                if tool != "codex":
                    config["skills"].append({"kind": kind, "id": ident})
        self._write(config)

    def add_from_claude(self, kind: str, ident: str) -> None:
        self.add(kind, ident, "claude")

    def remove(self, kind: str, ident: str, tool: str = "claude") -> None:
        config = self.config()
        if kind == "mcp":
            config["mcp"] = [e for e in config["mcp"] if e["id"] != ident]
        else:
            match = lambda e: e["kind"] == kind and e["id"] == ident
            removed = [e for e in config["skills"] if match(e) and e.get("source") == "attention"]
            if removed:  # one the secretary installed itself: gone for both tools
                config["skills"] = [e for e in config["skills"] if not (match(e) and e.get("source") == "attention")]
                shutil.rmtree(self.dir / "skills" / ident, ignore_errors=True)
            elif tool == "codex":
                config["codex_skills"] = [e for e in self._tool_entries(config, "codex") if not match(e)]
            else:
                config["skills"] = [e for e in config["skills"] if not match(e)]
        self._write(config)

    def install_skill(self, folder: Path) -> str:
        """The secretary installs a skill it prepared (a folder with SKILL.md); it is copied into Attention's kit."""
        folder = Path(folder).expanduser()
        if not (folder / "SKILL.md").is_file():
            raise ValueError(tr("这个文件夹里没有 SKILL.md，不是一个 Skill"))
        ident = re.sub(r"[^A-Za-z0-9._-]", "-", _frontmatter(folder / "SKILL.md").get("name") or folder.name)[:80]
        if not ident or not NAME.match(ident):
            raise ValueError(tr("Skill 名字无效"))
        target = self.dir / "skills" / ident
        if target.resolve() != folder.resolve():
            shutil.rmtree(target, ignore_errors=True)
            shutil.copytree(folder, target, symlinks=False)
        config = self.config()
        if not any(e["id"] == ident and e.get("source") == "attention" for e in config["skills"]):
            config["skills"].append({"kind": "skill", "id": ident, "source": "attention"})
        self._write(config)
        return ident

    def install_mcp(self, name: str, server: dict) -> None:
        if not NAME.match(name or "") or name == "host":
            raise ValueError(tr("MCP 名字无效"))
        if not isinstance(server, dict) or not (server.get("command") or server.get("url")):
            raise ValueError(tr("MCP 配置需要 command（本机程序）或 url（远程服务）"))
        config = self.config()
        config["mcp"] = [e for e in config["mcp"] if e["id"] != name] + [{"id": name, "source": "attention", "config": server}]
        self._write(config)

    # ---- translation for Claude Code -------------------------------------------------------------------------
    def claude_launch(self, home: Path) -> tuple[list[Path], dict, str]:
        """Plugin directories, MCP servers and persona text for one Claude Code launch of the secretary."""
        config = self.config()
        skills, plugins, own, claude_mcp = self._claude_skills(), self._claude_plugins(), self._own_skills(), self._claude_mcp()
        bundle = Path(home) / "secretary-skills"
        shutil.rmtree(bundle, ignore_errors=True)
        (bundle / ".claude-plugin").mkdir(parents=True)
        (bundle / ".claude-plugin" / "plugin.json").write_text(json.dumps({
            "name": "attention-secretary-skills", "description": "Skills the user chose for the Attention secretary"}))
        (bundle / "skills").mkdir()
        plugin_dirs = [bundle]
        for entry in config["skills"]:
            if entry["kind"] == "plugin":
                item = plugins.get(entry["id"])
                if item:
                    plugin_dirs.append(Path(item["path"]))
                continue
            item = (own if entry.get("source") == "attention" else skills).get(entry["id"])
            if item:
                link = bundle / "skills" / entry["id"]
                if not link.exists():
                    link.symlink_to(item["path"], target_is_directory=True)
        servers = {}
        for entry in config["mcp"]:
            server = entry.get("config") if entry.get("source") == "attention" else (claude_mcp.get(entry["id"]) or {}).get("config")
            if server:
                servers[entry["id"]] = server
        return plugin_dirs, servers, self.persona()

    # ---- translation for Codex -------------------------------------------------------------------------------
    def codex_launch(self, workspace: Path) -> list[str]:
        """Prepare one Codex launch of the secretary: link Attention's own Skills (and the bundled plain-speech one)
        into the working folder, and return the SKILL.md paths of the user's Codex Skills left unticked, which this
        session switches off."""
        config = self.config()
        pools, own = self._pools("codex"), self._own_skills()
        chosen = {(e["kind"], e["id"]) for e in self._tool_entries(config, "codex", pools)}
        off = [path for pool in (pools["skill"], pools["plugin"]) for item in pool.values()
               if (item["kind"], item["id"]) not in chosen for path in item["skill_files"]]
        folder = Path(workspace) / CODEX_SKILLS
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True, mode=0o700)
        names = {Path(p).parent.name for p in (f for item in pools["skill"].values() if (item["kind"], item["id"]) in chosen
                                                for f in item["skill_files"])}
        links = [own[e["id"]]["path"] for e in config["skills"] if e.get("source") == "attention" and e["id"] in own]
        links += [str(p) for p in bundled_skills() if p.name not in names]
        for target in links:
            link = folder / Path(target).name
            if not link.exists():
                link.symlink_to(target, target_is_directory=True)
        return off


CODEX_SKILLS = Path(".agents") / "skills"
REMOTE_PLUGINS = "openai-curated-remote"


def bundled_plugins() -> list[Path]:
    """Plugins Attention ships for the secretary, always on: its own Skills and plain speech."""
    root = Path(__file__).resolve().parent / "resources" / "plugins"
    return sorted(p.parent.parent for p in root.glob("*/.claude-plugin/plugin.json"))


def bundled_skills() -> list[Path]:
    """The Skills inside those plugins (Codex gets them as folders)."""
    return sorted(skill.parent for plugin in bundled_plugins() for skill in plugin.glob("skills/*/SKILL.md"))


def _bundled_listing() -> list[dict]:
    found = []
    for folder in bundled_skills():
        meta = _frontmatter(folder / "SKILL.md")
        found.append({"kind": "skill", "id": "attention-builtin/" + folder.name, "name": meta.get("name", folder.name),
                      "description": _first_line(meta.get("description", "")), "source": "builtin"})
    return found


def codex_shared_skills(workspace: Path) -> list[str]:
    """The secretary's own Skills linked into the shared working folder: other Codex sessions there switch them off."""
    return sorted(str(p) for p in (Path(workspace) / CODEX_SKILLS).glob("*/SKILL.md"))


def _describe_mcp(config: dict) -> str:
    if not isinstance(config, dict):
        return ""
    if config.get("url"):
        return tr("远程服务 {url}", url=config["url"])
    if config.get("command"):
        return tr("本机程序 ") + " ".join([str(config["command"]), *map(str, config.get("args", [])[:3])])[:140]
    return ""
