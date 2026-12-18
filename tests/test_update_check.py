"""Once a day at most, Attention asks GitHub for the latest version number; it never installs anything itself."""
from datetime import timedelta

from attention import __version__, release
from attention.release import UpdateCheck, parse


def make(store, case, found):
    calls = []

    def fetch():
        calls.append(1)
        return found
    return UpdateCheck(store, case.clock, fetch=fetch), calls


def test_skipped_until_the_repository_is_published(store, case, monkeypatch):
    monkeypatch.setattr(release, "REPOSITORY", "")
    check, calls = make(store, case, {"version": "9.0.0"})
    assert not check.due() and check.state()["published"] is False


def test_newer_release_is_reported_and_checked_once_a_day(store, case, monkeypatch):
    monkeypatch.setattr(release, "REPOSITORY", "someone/attention")
    major, minor, patch = parse(__version__)
    check, calls = make(store, case, {"version": f"{major}.{minor + 1}.0", "url": "https://example/release"})
    assert check.due()
    check.run()
    state = check.state()
    assert state["latest"] == f"{major}.{minor + 1}.0" and state["url"] == "https://example/release"
    assert not check.due()                      # checked just now
    case.clock.advance(25 * 3600)
    assert check.due()                          # a day later: check again


def test_same_or_older_release_is_not_news(store, case, monkeypatch):
    monkeypatch.setattr(release, "REPOSITORY", "someone/attention")
    check, _ = make(store, case, {"version": __version__})
    check.run()
    assert check.state()["latest"] is None


def test_offline_is_harmless(store, case, monkeypatch):
    monkeypatch.setattr(release, "REPOSITORY", "someone/attention")
    check, calls = make(store, case, None)

    def offline():
        raise OSError("no network")
    UpdateCheck(store, case.clock, fetch=offline).run()   # no exception; just tries again tomorrow
    assert check.state()["latest"] is None


def test_tls_falls_back_to_the_macos_roots_when_the_bundled_openssl_has_none(tmp_path, monkeypatch):
    """The packaged backend's OpenSSL points at the build machine's Python, so it would trust nothing on a user's Mac."""
    import ssl
    from attention import tls
    loaded = []
    class Empty:
        def cert_store_stats(self): return {"x509_ca": 0}
        def load_verify_locations(self, cafile): loaded.append(cafile)
    monkeypatch.setattr(ssl, "create_default_context", lambda: Empty())
    roots = tmp_path / "cert.pem"; roots.write_text("x")
    tls.context(roots)
    assert loaded == [str(roots)]


def test_the_update_check_verifies_with_that_context():
    from attention.release import latest_release
    import io, json, ssl
    seen = {}
    class Response(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *rest): return False
    def opener(request, timeout, context):
        seen["context"] = context
        return Response(json.dumps({"tag_name": "v0.2.0"}).encode())
    assert latest_release("owner/name", opener=opener)["version"] == "0.2.0"
    assert isinstance(seen["context"], ssl.SSLContext) and seen["context"].verify_mode == ssl.CERT_REQUIRED


def test_a_downloaded_new_version_is_ready_to_install(store, case, monkeypatch, tmp_path):
    """The app downloads the new version in the background; then 关于 offers 重启并更新 instead of downloading again."""
    import json
    monkeypatch.setattr(release, "REPOSITORY", "someone/attention")
    major, minor, patch = parse(__version__)
    latest = f"{major}.{minor + 1}.0"
    check, _ = make(store, case, {"version": latest})
    check.root = tmp_path
    check.run()
    assert check.state()["downloaded"] is False
    (tmp_path / "updates").mkdir()
    (tmp_path / "updates" / "ready.json").write_text(json.dumps({"version": f"{major}.{minor}.{patch}"}))
    assert check.state()["downloaded"] is False          # an older download doesn't count
    (tmp_path / "updates" / "ready.json").write_text(json.dumps({"version": latest}))
    assert check.state()["downloaded"] is True


def test_a_start_or_a_wake_catches_up_after_a_few_hours(store, case, monkeypatch):
    """2026-12-10: 0.1.10 came out hours after the daily check, and the app said 「已是最新版本」 until the next day."""
    monkeypatch.setattr(release, "REPOSITORY", "someone/attention")
    check, calls = make(store, case, {"version": __version__})
    check.run()
    case.clock.advance(4 * 3600)
    assert not check.due()                      # nothing happened since: still once a day
    check.nudge()                               # the Mac woke (or the Host started)
    assert check.due()
    check.run()
    check.nudge()
    case.clock.advance(3600)
    assert not check.due()                      # checked an hour ago: no need yet
    fresh = UpdateCheck(store, case.clock, fetch=lambda: None)
    case.clock.advance(3 * 3600)
    assert fresh.due()                          # a new Host (start) counts as a wake


def test_what_a_version_changed_comes_in_both_languages(store, case, monkeypatch):
    monkeypatch.setattr(release, "REPOSITORY", "someone/attention")
    major, minor, patch = parse(__version__)
    body = "## 中文\n- 秘书记得更多\n\n## English\n- The secretary remembers more\n\n**Full Changelog**: x"
    check, _ = make(store, case, {"version": f"{major}.{minor + 1}.0", "notes": body})
    check.run()
    state = check.state()
    assert state["latest_notes"] == {"zh": ["秘书记得更多"], "en": ["The secretary remembers more"]}
    assert state["notes"] == release.bundled_notes(__version__)      # this version's own lines, from the app itself
    old, _ = make(store, case, {"version": __version__, "notes": body})
    old.run()
    assert old.state()["latest_notes"] == {"zh": [], "en": []}       # nothing newer: nothing to announce


def test_every_release_note_is_short_and_in_both_languages():
    files = sorted(release.NOTES.glob("*.md"))
    assert files
    for file in files:
        assert parse(file.stem), file.name
        found = release.notes(file.read_text(encoding="utf-8"))
        for language, lines in found.items():
            assert 1 <= len(lines) <= 4, (file.name, language)
            assert all(len(line) <= (40 if language == "zh" else 100) for line in lines), (file.name, language)
