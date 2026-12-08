from pathlib import Path
import re
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from attention.community import public_config
from attention.api.routes import create_app
from attention.contracts import RuntimeSettings
from attention.daemon import build_host

ROOT = Path(__file__).resolve().parents[1]


def test_feedback_stays_in_about_without_duplicate_sidebar_entry():
    page = (ROOT / "src/attention/resources/web/secretary.html").read_text()
    navigation = page.split("<nav ", 1)[1].split("</nav>", 1)[0]
    assert re.findall(r'data-page="([^"]+)"', navigation) == [
        "today", "terminal", "work", "done", "settings", "about",
    ]
    about = page.split('<section id="about"', 1)[1].split('<section id="terminal"', 1)[0]
    assert 'id="community-link"' in about


def test_config_is_only_the_author_invite_and_no_identifiers():
    assert public_config() == {"invite_url":"https://discord.gg/FJrfsAcnTR","feedback_url":None,
                               "name":"Attention","expiry":"author_declared_never","verified":False}
    for bad in ["", "https://discord.gg:443/abc", "http://discord.gg/abc", "https://user@discord.gg/abc",
                "https://discord.gg/abc?identity=1", "https://discord.gg/abc#identity", "https://evil.example/abc", []]:
        assert public_config(bad)["invite_url"] is None


def test_community_endpoint_requires_local_capability_and_no_network(case):
    host = build_host(case.paths, RuntimeSettings())
    app = create_app(host, case.paths, RuntimeSettings())
    app.state.auth.bind_origin("http://127.0.0.1:8765")
    try:
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            assert client.get("/v1/community").status_code == 401
            result = client.get("/v1/community",headers={"Authorization":"Bearer "+app.state.auth.ui_token})
            assert result.status_code == 200 and result.json() == public_config()
            assert host.store.pending() == []
    finally:
        host.store.close()


def test_actual_community_ui_capability_retry_and_feedback_copy():
    if not shutil.which("node"):
        pytest.skip("node required")
    result = subprocess.run(["node",str(ROOT/"tests/js/community_harness.js"),
                             str(ROOT/"src/attention/resources/web/secretary.js")],capture_output=True,text=True,timeout=15)
    assert result.returncode == 0,result.stdout+result.stderr
