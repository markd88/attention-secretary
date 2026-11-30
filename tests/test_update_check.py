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


def test_user_can_turn_it_off_and_offline_is_harmless(store, case, monkeypatch):
    monkeypatch.setattr(release, "REPOSITORY", "someone/attention")
    check, calls = make(store, case, None)
    check.set_enabled(False)
    assert not check.due() and check.state()["enabled"] is False
    check.set_enabled(True)

    def offline():
        raise OSError("no network")
    UpdateCheck(store, case.clock, fetch=offline).run()   # no exception; just tries again tomorrow
    assert check.state()["latest"] is None
