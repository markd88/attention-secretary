"""Readable export remains; retired backup and recovery entry points stay unavailable."""
from factories import seed
import importlib.util
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from attention.api.routes import create_app
from attention.cli import main
from attention.contracts import RuntimeSettings
from attention.daemon import build_host

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("command", ["backup", "restore-backup"])
def test_retired_cli_commands_are_rejected_without_touching_files(command, tmp_path, capsys):
    data = tmp_path / "data"
    data.mkdir()
    sentinel = data / "existing.txt"
    sentinel.write_text("keep")
    archive = tmp_path / "existing.attention-backup"
    archive.write_bytes(b"existing user archive")
    destination = tmp_path / "new-data"
    arguments = (
        ["--root-dir", str(data), "--output", str(destination)]
        if command == "backup"
        else ["--file", str(archive), "--destination", str(destination), "--apply"]
    )
    with pytest.raises(SystemExit) as error:
        main([command, *arguments])
    assert error.value.code == 2
    assert "invalid choice" in capsys.readouterr().err
    assert sentinel.read_text() == "keep"
    assert list(data.iterdir()) == [sentinel]
    assert archive.read_bytes() == b"existing user archive"
    assert not destination.exists()


def test_cli_help_and_package_no_longer_offer_backup(capsys):
    with pytest.raises(SystemExit) as error:
        main(["--help"])
    assert error.value.code == 0
    assert "backup" not in capsys.readouterr().out
    assert importlib.util.find_spec("attention.backup") is None


def test_backup_endpoint_is_gone_and_readable_export_still_works(case):
    host = seed(build_host(case.paths, RuntimeSettings()))
    app = create_app(host, case.paths, RuntimeSettings())
    origin = "http://127.0.0.1:8765"
    app.state.auth.bind_origin(origin)
    try:
        with TestClient(app, base_url=origin) as client:
            assert client.get("/v1/ledger/export").status_code == 401
            client.headers.update({"Authorization": "Bearer " + app.state.auth.ui_token, "Origin": origin})
            before = host.ledger.list_items(limit=200)
            assert client.get("/v1/backup/download").status_code == 404
            response = client.get("/v1/ledger/export")
            assert response.status_code == 200
            assert response.text == host.ledger.export_markdown()
            assert "secretary-ledger.md" in response.headers["Content-Disposition"]
            assert host.ledger.list_items(limit=200) == before
            page = client.get("/").text
            assert 'id="export-readable"' in page
            for element in ("backup-data", "restore-backup", "show-archived", "archived-items"):
                assert f'id="{element}"' not in page
    finally:
        host.store.close()


def test_web_and_native_have_no_retired_handlers():
    web = (ROOT / "src/attention/resources/web/secretary.js").read_text()
    shell = (ROOT / "native/WorkWindow.swift").read_text()
    client = (ROOT / "native/ServiceClient.swift").read_text()
    for name in ("exportBackup", "restoreBackup", "/v1/backup/download", "/v1/archived-items"):
        assert name not in web + shell + client
    assert '"exportLedger"' in shell
    assert "/v1/ledger/export" in web and "/v1/ledger/export" in client
    for element in ("backup-data", "restore-backup", "show-archived", "archived-items"):
        assert element not in web


def test_a_finished_export_says_where_the_file_went():
    """User feedback 2026-12-08: exporting showed nothing afterwards."""
    shell = (ROOT / "native/WorkWindow.swift").read_text()
    saved = shell.split('if message.name == "exportLedger"', 1)[1].split('if message.name == "openExecution"', 1)[0]
    assert saved.index("data.write(to: selected") < saved.index("window.ddExported")   # only after the file is written
    web = (ROOT / "src/attention/resources/web/secretary.js").read_text()
    assert "window.ddExported = path =>" in web and 't("已导出到 {path}"' in web
