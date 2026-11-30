"""First launch: the welcome screen runs the free checks, then the model check, and records when it's done."""
from fastapi.testclient import TestClient

from attention.api.routes import create_app
from attention.contracts import RuntimeSettings
from attention.daemon import build_host


def client_for(host, case):
    app = create_app(host, case.paths, RuntimeSettings())
    app.state.auth.bind_origin("http://127.0.0.1:8765")
    headers = {"Authorization": "Bearer " + app.state.auth.ui_token, "Origin": "http://127.0.0.1:8765"}
    return TestClient(app, base_url="http://127.0.0.1:8765"), headers


def test_free_checks_first_then_the_model_check(case):
    host = build_host(case.paths, RuntimeSettings())
    calls = []
    host.preflight = type("P", (), {"check": lambda self, call_model: calls.append(call_model) or {"ok": True, "checks": []}})()
    client, headers = client_for(host, case)
    assert client.post("/v1/setup/check", headers=headers, json={"model": False}).json()["ok"]
    assert client.post("/v1/setup/check", headers=headers, json={}).json()["ok"]
    assert calls == [False, True]
    host.store.close()


def test_new_install_sees_the_welcome_screen_until_it_finishes(case):
    host = build_host(case.paths, RuntimeSettings())
    client, headers = client_for(host, case)
    assert client.get("/v1/status", headers=headers).json()["service"]["onboarded"] is False
    client.post("/v1/onboarding/done", headers=headers, json={})
    assert client.get("/v1/status", headers=headers).json()["service"]["onboarded"] is True
    host.store.close()


