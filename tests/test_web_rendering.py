"""App-owned resources and inert artifact delivery, not source-text snapshots."""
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
