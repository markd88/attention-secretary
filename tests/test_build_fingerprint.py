from pathlib import Path
import importlib.util

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("attention_verify", ROOT / "scripts/verify.py")
verify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verify)


def test_fingerprint_covers_installer_and_build_configuration(tmp_path):
    for relative in ("src/example.py", "native/main.swift", "scripts/build_app.py", "vendor/plan_writer/scripts/write.py",
                     "pyproject.toml", "requirements-build.txt", ".github/workflows/verify.yml", "packaging/npm/package.json",
                     "packaging/npm/bin/attention.js"):
        file = tmp_path / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("baseline")
    original = verify.source_fingerprint(tmp_path)
    for relative in ("requirements-build.txt", ".github/workflows/verify.yml", "packaging/npm/package.json", "packaging/npm/bin/attention.js"):
        file = tmp_path / relative
        file.write_text("changed")
        assert verify.source_fingerprint(tmp_path) != original, relative
        file.write_text("baseline")
    private = tmp_path / ".private/notes.md"
    private.parent.mkdir(); private.write_text("private")
    assert verify.source_fingerprint(tmp_path) == original
