"""The user can name the secretary; the window shows that name."""
from fastapi.testclient import TestClient
import pytest

from attention.api.routes import create_app
from attention.contracts import RuntimeSettings
from attention.daemon import build_host


@pytest.fixture
def client(case):
    host = build_host(case.paths, RuntimeSettings())
    app = create_app(host, case.paths, RuntimeSettings())
    app.state.auth.bind_origin("http://127.0.0.1:8765")
    test_client = TestClient(app, base_url="http://127.0.0.1:8765")
    test_client.headers.update({"Authorization": "Bearer " + app.state.auth.ui_token, "Origin": "http://127.0.0.1:8765"})
    yield test_client
    host.store.close()


def test_default_name_and_user_rename_persists(client):
    # None means unnamed; the window renders its default in the selected language.
    assert client.get("/v1/secretary").json()["secretary_name"] is None
    assert client.post("/v1/secretary/name", json={"name": "  小D  "}).status_code == 200
    assert client.get("/v1/secretary").json()["secretary_name"] == "小D"
    assert client.post("/v1/settings/language", json={"language": "en"}).status_code == 200
    assert client.get("/v1/secretary").json()["secretary_name"] == "小D"


@pytest.mark.parametrize("name", ["", "   ", "x" * 21, "a\nb"])
def test_invalid_names_are_refused(client, name):
    assert client.post("/v1/secretary/name", json={"name": name}).status_code == 422
    # None means unnamed; the window renders its default in the selected language.
    assert client.get("/v1/secretary").json()["secretary_name"] is None
