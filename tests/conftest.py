from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from factories import FakeClock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def component(name: str):
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as error:
        if error.name == "attention" or (error.name and error.name.startswith("attention.")):
            pytest.fail(f"Required application behavior is not implemented: {name}", pytrace=False)
        raise


@pytest.fixture(autouse=True)
def chinese_interface(monkeypatch):
    """Tests read the Chinese source text; the machine's own language must not change what they see."""
    from attention import i18n
    monkeypatch.setattr(i18n, "system_language", lambda run=None: "zh")
    monkeypatch.setattr(i18n, "_language", "zh")


@pytest.fixture(autouse=True)
def private_claude_config(tmp_path_factory, monkeypatch):
    """Agents use the default Claude config directory, like a Terminal does. In tests that must never be the real one."""
    config = tmp_path_factory.mktemp("claude-config")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    return config


@pytest.fixture(autouse=True)
def isolate_bundled_codex(tmp_path, monkeypatch):
    from attention.agents import codex
    monkeypatch.setattr(codex, "SYSTEM_APPLICATIONS", tmp_path / "Applications")


@pytest.fixture
def case(tmp_path):
    # A user file outside Attention's data folder, for tests about what agents may touch.
    outside = tmp_path / "user-files" / "notes.md"
    outside.parent.mkdir(parents=True)
    outside.write_text("# Notes\n\nA file of the user's own.\n", encoding="utf-8")
    paths = component("attention.config").RuntimePaths(root_dir=tmp_path / "runtime")
    return SimpleNamespace(root=tmp_path, paths=paths, outside=outside, clock=FakeClock(), repo=None)


class LazyStore:
    """Delay a missing-interface assertion until the test body, not fixture collection."""
    def __init__(self, case):
        self.case = case
        self.instance = None

    def __getattr__(self, name):
        if self.instance is None:
            cls = component("attention.runtime.store").RuntimeStore
            self.instance = cls(self.case.paths.database_path(), self.case.clock)
            self.instance.migrate()
        return getattr(self.instance, name)


@pytest.fixture
def store(case):
    lazy = LazyStore(case)
    case.repo = component("attention.business.ledger").TaskRecords(lazy, case.paths)
    yield lazy
    if lazy.instance is not None:
        lazy.instance.close()


@pytest.fixture(autouse=True)
def isolate_codex_home(tmp_path, monkeypatch):
    """Sessions started in tests never look through the developer's own Codex session records."""
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
