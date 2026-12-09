"""App-owned resources and inert artifact delivery, not source-text snapshots."""
import pytest
from fastapi.testclient import TestClient

from conftest import component
from attention.contracts import RuntimeSettings
from test_api import api


def test_work_window_served_with_local_only_csp(case, store):
    app, client, headers, host, model = api(case, store)
    response = client.get("/")
    assert response.status_code == 200
    assert "default-src 'self'" in response.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert client.get("/secretary.js").status_code == 200
    assert client.get("/app.css").status_code == 200
    assert client.get("/favicon.svg").status_code == 200
    assert client.get("/app.js").status_code == 404


def test_app_assets_and_private_views_are_not_cached(case, store):
    app, client, headers, host, model = api(case, store)
    assert client.get("/secretary.js").headers.get("cache-control") == "no-store"
    assert client.get("/v1/status", headers=headers).headers.get("cache-control") == "no-store"


def test_markdown_script_not_executed(case, store):
    app, client, headers, host, model = api(case, store)
    artifact = host.artifacts.save("g1", "r1", b"<script>window.bad=true</script>", "report", [])
    response = client.get(f"/v1/artifacts/{artifact.artifact_id}", headers=headers)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert response.headers["x-content-type-options"] == "nosniff"


def test_artifact_route_rejects_traversal(case, store):
    app, client, headers, host, model = api(case, store)
    assert client.get("/v1/artifacts/..%2F..%2Fsecret", headers=headers).status_code in {400,404}


def test_redraws_keep_what_the_user_opened_or_typed():
    """User feedback 2026-12-08: 「更早」 folded itself a few seconds after it was opened. Sections redraw when data
    changes; opened groups and menus, typed answers and the cursor must survive that."""
    import shutil
    import subprocess
    from pathlib import Path
    if not shutil.which("node"):
        pytest.skip("node is required")
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(["node", str(root / "tests/js/redraw_keeps_state_harness.js"), str(root / "src/attention/resources/web/secretary.js")],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert "keep what the user opened" in result.stdout


def test_marking_an_item_done_closes_its_details():
    """User feedback 2026-12-08: after 「标记完成」 the details stayed open, now showing the done item."""
    import shutil
    import subprocess
    from pathlib import Path
    if not shutil.which("node"):
        pytest.skip("node is required")
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(["node", str(root / "tests/js/complete_item_harness.js"), str(root / "src/attention/resources/web/secretary.js")],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert "details close" in result.stdout


def test_the_update_card_follows_the_background_download():
    """User feedback 2026-12-08: a progress bar while downloading; then 「下载好了，秘书空闲时会自动更新」, no button."""
    import shutil
    import subprocess
    from pathlib import Path
    if not shutil.which("node"):
        pytest.skip("node is required")
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(["node", str(root / "tests/js/update_card_harness.js"), str(root / "src/attention/resources/web/secretary.js")],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert "installs by itself" in result.stdout


def test_a_delete_the_secretary_asks_for_is_confirmed_where_the_user_is():
    """User feedback 2026-12-08: asked in the secretary's chat, the confirmation was a card on the Today page."""
    import shutil
    import subprocess
    from pathlib import Path
    if not shutil.which("node"):
        pytest.skip("node is required")
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(["node", str(root / "tests/js/requested_delete_harness.js"), str(root / "src/attention/resources/web/secretary.js")],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert "once each" in result.stdout


def test_errors_never_show_the_servers_own_words():
    """User feedback 2026-12-09: 「记录或授权已变化，请刷新后重试。Artifact integrity check failed」. The server's reasons are
    for logs; the user gets a plain sentence for each known one and a plain fallback for the rest."""
    import shutil
    import subprocess
    from pathlib import Path
    if not shutil.which("node"):
        pytest.skip("node is required")
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(["node", str(root / "tests/js/api_errors_harness.js"), str(root / "src/attention/resources/web/secretary.js")],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert "never the server's words" in result.stdout


def test_todays_check_follows_the_item():
    import shutil
    import subprocess
    from pathlib import Path
    if not shutil.which("node"):
        pytest.skip("node is required")
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(["node", str(root / "tests/js/today_marks_harness.js"), str(root / "src/attention/resources/web/secretary.js")],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert "follow the item" in result.stdout


def test_did_part_of_it_goes_straight_to_the_secretary():
    """User feedback 2026-12-09: the secretary needs to know how far it got, and the moment is right after marking."""
    from pathlib import Path
    web = (Path(__file__).resolve().parents[1] / "src/attention/resources/web/secretary.js").read_text()
    choose = web.split("const choose = (label,state) =>", 1)[1].split("choices.append(", 1)[0]
    assert choose.index("await markToday(entry,state)") < choose.index('if(state === "progress") tellProgress(entry.text)')
    tell = web.split("function tellProgress(title) {", 1)[1].split("\n  }", 1)[0]
    assert 'openTerminal("secretary")' in tell and '关于「{title}」：今天做了' in tell and "\\r" not in tell   # typed, not sent
    assert 't("说说进展 →")' in web and 'node("span",t("做了一部分")' not in web                            # ◐ says it
