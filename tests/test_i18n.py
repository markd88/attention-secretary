"""Every Chinese string the window, the Host and the menu bar can show has an English version."""
import importlib.util
from pathlib import Path
import re

from attention.i18n import system_language as mac_system_language

ROOT = Path(__file__).resolve().parents[1]


def english_table() -> dict:
    """strings.js is a JS object literal of plain "key": "value" pairs; read them without running JS."""
    text = (ROOT / "src/attention/resources/web/strings.js").read_text(encoding="utf-8")
    body = text.split("en: {", 1)[1]
    pairs = re.findall(r'"((?:[^"\\]|\\.)*)"\s*:\s*"((?:[^"\\]|\\.)*)"', body)
    return {key.replace('\\"', '"'): value for key, value in pairs}


def test_every_window_string_has_english():
    spec = importlib.util.spec_from_file_location("extract", ROOT / "tests/js/extract_strings.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    table = english_table()
    missing = sorted(s for s in module.strings() if s not in table)
    assert missing == [], "No English for: " + " | ".join(missing)
    placeholders = lambda s: sorted(re.findall(r"\{(\w+)\}", s))
    wrong = [k for k, v in table.items() if placeholders(k) != placeholders(v)]
    assert wrong == [], "Placeholders differ: " + " | ".join(wrong)


# Text the window shows but doesn't contain: it comes from the Host (ToolUnavailable in goals/secretary.py, one per tool).
FROM_THE_HOST = {
    "这个任务原来是用 Claude Code 做的，但现在 Claude Code 用不了（找不到命令，或运行出错）。",
    "这个任务原来是用 Codex 做的，但现在 Codex 用不了（找不到命令，或运行出错）。",
}


def test_every_english_window_string_is_still_used_and_listed_once():
    text = (ROOT / "src/attention/resources/web/strings.js").read_text(encoding="utf-8").split("en: {", 1)[1]
    keys = [key.replace('\\"', '"') for key, _ in re.findall(r'"((?:[^"\\]|\\.)*)"\s*:\s*"((?:[^"\\]|\\.)*)"', text)]
    twice = sorted({key for key in keys if keys.count(key) > 1})
    assert twice == [], "Listed twice: " + " | ".join(twice)
    web = ROOT / "src/attention/resources/web"
    script, page = (web / "secretary.js").read_text(encoding="utf-8"), (web / "secretary.html").read_text(encoding="utf-8")
    # A whole string literal in the script, or a whole text or attribute value in the page (not part of a longer one).
    page_texts = {part.strip() for part in re.split(r'[<>"]', page)}
    used = lambda key: any(q + key + q in script for q in "\"'`") or key in page_texts
    unused = sorted(key for key in keys if not used(key) and key not in FROM_THE_HOST)
    assert unused == [], "No longer shown anywhere: " + " | ".join(unused)
    host = (ROOT / "src/attention/goals/secretary.py").read_text(encoding="utf-8")
    assert "但现在 {names[tool]} 用不了（找不到命令，或运行出错）。" in host   # FROM_THE_HOST still matches its source


def test_every_host_string_has_english():
    from attention import i18n
    sources = [ROOT / "src/attention/agents/preflight.py", ROOT / "src/attention/secretary_kit.py", ROOT / "src/attention/goals/secretary.py",
               ROOT / "src/attention/api/secretary.py", ROOT / "src/attention/cli.py", ROOT / "src/attention/agents/user_claude.py"]
    used = set()
    for path in sources:
        used |= set(re.findall(r'\btr\(\s*"((?:[^"\\]|\\.)*)"', path.read_text(encoding="utf-8")))
    used |= {"无法运行登录终端", "登录终端没有返回环境信息"}  # shell_error values, translated where shown
    used |= set(__import__("attention.goals.secretary", fromlist=["REPORT_KIND"]).REPORT_KIND.values()) | {"有回报"}
    missing = sorted(s.replace('\\"', '"') for s in used if s.replace('\\"', '"') not in i18n.EN)
    assert missing == [], "No English for: " + " | ".join(missing)


def test_switching_language_changes_host_text(store):
    from attention import i18n
    i18n.save(store, "en")
    try:
        assert i18n.tr("{time} 例行检查", time="10:30") == "10:30 Routine check"
        assert i18n.load(store) == "en"
    finally:
        i18n.save(store, "zh")
    assert i18n.tr("{time} 例行检查", time="10:30") == "10:30 例行检查"


def test_every_menu_bar_string_has_english():
    swift = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "native").glob("*.swift") if p.name != "Strings.swift")
    used = set(re.findall(r'\bL\("((?:[^"\\]|\\.)*)"', swift))
    table = (ROOT / "native/Strings.swift").read_text(encoding="utf-8")
    english = set(re.findall(r'^\s*"((?:[^"\\]|\\.)*)"\s*:', table, re.M))
    assert sorted(used - english) == []
    assert len(english) == len(re.findall(r'^\s*"((?:[^"\\]|\\.)*)"\s*:', table, re.M)), "Duplicate native translation key"


def test_fresh_english_install_keeps_english_after_restart(case, monkeypatch):
    from attention import i18n
    from attention.contracts import RuntimeSettings
    from attention.daemon import build_host
    monkeypatch.setattr(i18n, "system_language", lambda: "en")
    for _ in range(2):
        host = build_host(case.paths, RuntimeSettings())
        try:
            assert i18n.current() == "en"
            with host.store.transaction() as connection:
                assert connection.execute("SELECT value_json FROM settings WHERE key='ui_language'").fetchone()[0] == '"en"'
        finally:
            host.store.close()


def test_user_language_choice_survives_host_restart(case, monkeypatch):
    from attention import i18n
    from attention.contracts import RuntimeSettings
    from attention.daemon import build_host
    host = build_host(case.paths, RuntimeSettings())
    i18n.save(host.store, "en")
    host.store.close()
    host = build_host(case.paths, RuntimeSettings())
    try:
        assert i18n.current() == "en"
    finally:
        host.store.close()


def test_language_api_is_authenticated_validated_and_durable(case):
    from fastapi.testclient import TestClient
    from attention.api.routes import create_app
    from attention.contracts import RuntimeSettings
    from attention.daemon import build_host
    host = build_host(case.paths, RuntimeSettings())
    app = create_app(host, case.paths, RuntimeSettings())
    origin = "http://127.0.0.1:8765"
    app.state.auth.bind_origin(origin)
    headers = {"Authorization": "Bearer " + app.state.auth.ui_token, "Origin": origin}
    try:
        with TestClient(app, base_url=origin) as client:
            assert client.post("/v1/settings/language", json={"language": "en"}).status_code == 401
            assert client.post("/v1/settings/language", headers={"Authorization": headers["Authorization"]}, json={"language": "en"}).status_code == 403
            for body in [None, [], {}, {"language": None}, {"language": []}, {"language": "fr"}, {"language": "en", "extra": True}]:
                assert client.post("/v1/settings/language", headers=headers, json=body).status_code == 422
            assert client.get("/v1/status", headers=headers).json()["service"]["language"] == "zh"
            assert client.post("/v1/settings/language", headers=headers, json={"language": "zh"}).status_code == 200
            assert not getattr(host, "_restart_pending", False)
            host.setup = {"ok": False, "summary": "旧语言提示"}
            response = client.post("/v1/settings/language", headers=headers, json={"language": "en"})
            assert response.json() == {"language": "en"}
            assert host._restart_pending and host.setup is None
            assert client.get("/v1/status", headers=headers).json()["service"]["language"] == "en"
            page = client.get("/")
            assert '<html lang="en">' in page.text
            assert 'src="/strings.js"' in page.text
            assert "script-src 'self'" in page.headers["Content-Security-Policy"]
            strings = client.get("/strings.js")
            assert strings.status_code == 200 and "text/javascript" in strings.headers["Content-Type"]
    finally:
        host.store.close()


def test_mac_language_uses_first_preference():
    from types import SimpleNamespace
    for output, expected in [('(en, "zh-Hans")', "en"), ('("zh-Hant", en)', "zh"), ('(ja, en)', "en"), ('', "zh")]:
        assert mac_system_language(run=lambda *args, **kwargs: SimpleNamespace(stdout=output)) == expected


def test_secretary_prompt_follows_language_even_without_a_kit(tmp_path):
    from attention import i18n
    from test_agent_adapter import make_adapter
    adapter, context, request, _ = make_adapter(tmp_path)
    context = context.model_copy(update={"goal_id": "__office__"})
    request = request.model_copy(update={"goal_id": "__office__"})
    i18n._language = "en"
    spec = adapter.build_launch(request, context)
    prompt = Path(spec.argv[spec.argv.index("--system-prompt-file") + 1]).read_text()
    assert "interface language is English" in prompt
    assert "Reply in the language of the user's own words" in prompt
    # The window puts 'About "<title>": ' (in the interface language) before what the user types; that isn't theirs.
    assert 'About "<title>":' in prompt and "item titles are not the user's words" in prompt



def test_every_badge_text_has_english():
    """The badge's texts sit in a table (BADGE_TEXT) and go through t() later, where the string scan can't see them."""
    web = (ROOT / "src/attention/resources/web/secretary.js").read_text(encoding="utf-8")
    block = web.split("const BADGE_TEXT = {", 1)[1].split("};", 1)[0]
    texts = re.findall(r':\s*"((?:[^"\\]|\\.)*)"', block)
    assert len(texts) >= 5
    table = english_table()
    assert sorted(s for s in texts if s not in table) == []
    swift = (ROOT / "native/StatusItem.swift").read_text(encoding="utf-8")
    for line in ("秘书没能启动", "秘书最近没能回复", "秘书在等你回答"):   # the menu bar's yellow lines
        assert f'L("{line}")' in swift
