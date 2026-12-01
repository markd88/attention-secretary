"""First launch: the welcome screen checks the tool can be started (no model call) and records when it's done."""
from fastapi.testclient import TestClient

from attention.api.routes import create_app
from attention.contracts import RuntimeSettings
from attention.daemon import build_host


def client_for(host, case):
    app = create_app(host, case.paths, RuntimeSettings())
    app.state.auth.bind_origin("http://127.0.0.1:8765")
    headers = {"Authorization": "Bearer " + app.state.auth.ui_token, "Origin": "http://127.0.0.1:8765"}
    return TestClient(app, base_url="http://127.0.0.1:8765"), headers


def test_the_setup_check_never_calls_the_model(case):
    """The welcome screen and "重新检查" only ask whether the tool can be started; the model is Claude's own business."""
    host = build_host(case.paths, RuntimeSettings())
    calls = []
    host.preflight = type("P", (), {"check": lambda self: calls.append("check") or {"ok": True, "checks": []}})()
    client, headers = client_for(host, case)
    assert client.post("/v1/setup/check", headers=headers, json={}).json()["ok"]
    assert calls == ["check"]
    host.store.close()


def test_new_install_sees_the_welcome_screen_until_it_finishes(case):
    host = build_host(case.paths, RuntimeSettings())
    client, headers = client_for(host, case)
    assert client.get("/v1/status", headers=headers).json()["service"]["onboarded"] is False
    client.post("/v1/onboarding/done", headers=headers, json={})
    assert client.get("/v1/status", headers=headers).json()["service"]["onboarded"] is True
    host.store.close()


