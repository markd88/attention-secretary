"""Native project-picker authority is limited to the owned main work-window document."""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def test_project_picker_rejects_remote_subframe_and_artifact_document(tmp_path):
    main = tmp_path / "main.swift"
    main.write_text('''import Foundation
let data = Data("{\\"origin\\":\\"http://127.0.0.1:8765\\",\\"boot_id\\":\\"fixture\\",\\"ui_capability\\":\\"abcdefghijklmnopqrstuvwxyz1234567890\\",\\"pid\\":1,\\"process_identity\\":\\"owned\\"}".utf8)
let endpoint = try! JSONDecoder().decode(ServiceEndpoint.self, from: data)
print(endpoint.allowsProjectPicker(URL(string: "http://127.0.0.1:8765/")!, isMainFrame: true))
print(endpoint.allowsProjectPicker(URL(string: "https://untrusted.example/")!, isMainFrame: true))
print(endpoint.allowsProjectPicker(URL(string: "http://127.0.0.1:8765/v1/artifacts/file")!, isMainFrame: true))
print(endpoint.allowsProjectPicker(URL(string: "http://127.0.0.1:8765/")!, isMainFrame: false))
''')
    binary = tmp_path / "native-picker-policy"
    compile = subprocess.run(["/usr/bin/xcrun","swiftc",str(ROOT / "native/Settings.swift"),str(main),"-o",str(binary)],capture_output=True,text=True,timeout=90)
    assert compile.returncode == 0, compile.stderr
    result = subprocess.run([str(binary)],capture_output=True,text=True,timeout=5)
    assert result.stdout.splitlines() == ["true","false","false","false"]
