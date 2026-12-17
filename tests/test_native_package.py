"""Native parser and build entry points; no LaunchAgent or live application installation."""
import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_native_endpoint_rejects_remote_and_private_file_failures(tmp_path):
    import json
    source = ROOT / "native/Settings.swift"
    assert source.exists(), "Native endpoint validation is not implemented"
    main = tmp_path / "main.swift"
    main.write_text('''import Foundation
do {
    let root = URL(fileURLWithPath: CommandLine.arguments[1]).deletingLastPathComponent().deletingLastPathComponent().path
    let settings = AppSettings(arguments: ["native", "--runtime-root", root])
    let endpoint = try ServiceEndpoint.load(from: settings.endpointFile)
    print(endpoint.origin)
} catch { exit(2) }
''')
    binary = tmp_path / "endpoint-reader"
    compile = subprocess.run(["/usr/bin/xcrun", "swiftc", str(source), str(main), "-o", str(binary)], capture_output=True, text=True, timeout=90)
    assert compile.returncode == 0, compile.stderr
    path = tmp_path / "runtime/endpoint.json"
    path.parent.mkdir()
    def check(origin, mode):
        path.write_text(json.dumps({"origin":origin,"boot_id":"fixture","ui_capability":"x"*40,"pid":123,"process_identity":"owned"}))
        path.chmod(mode)
        return subprocess.run([str(binary), str(path)], capture_output=True, timeout=5)
    assert check("http://127.0.0.1:8765", 0o600).returncode == 0
    for origin in ("https://remote.example", "http://localhost:90", "http://token@127.0.0.1:90", "http://127.0.0.1:90/path"):
        assert check(origin, 0o600).returncode != 0
    assert check("http://127.0.0.1:8765", 0o644).returncode != 0


def test_native_first_start_plan_requires_stable_owned_install(tmp_path):
    import json
    import plistlib
    home=tmp_path/"home"
    bundle=home/"Applications/Attention.app"
    backend=bundle/"Contents/Resources/backend/attention-backend"
    backend.parent.mkdir(parents=True);backend.write_text("#!/bin/sh\n");backend.chmod(0o700)
    main=tmp_path/"main.swift"
    main.write_text('''import Foundation
    do {
        let plan=try BackgroundStartPlan.make(bundle:URL(fileURLWithPath:CommandLine.arguments[1]),root:URL(fileURLWithPath:CommandLine.arguments[2]),home:URL(fileURLWithPath:CommandLine.arguments[3]))
        print(plan.arguments.joined(separator:"|"))
    } catch {exit(2)}
    ''')
    binary=tmp_path/"start-policy"
    result=subprocess.run(["/usr/bin/xcrun","swiftc",str(ROOT/"native/Settings.swift"),str(main),"-o",str(binary)],capture_output=True,text=True,timeout=90)
    assert result.returncode==0,result.stderr
    def probe(location=bundle):
        return subprocess.run([str(binary),str(location),str(home/".attention"),str(home)],capture_output=True,text=True,timeout=5)
    assert probe().stdout.startswith("install|--root-dir")
    assert probe(tmp_path/"Attention.app").returncode==2
    plist=home/"Library/LaunchAgents/ai.attention.host.plist";plist.parent.mkdir(parents=True)
    plist.write_bytes(plistlib.dumps({"Label":"ai.attention.host","ProgramArguments":[str(backend),"serve","--root-dir",str(home/".attention")]}));plist.chmod(0o600)
    assert probe().stdout.startswith("kickstart|")
    plist.chmod(0o644);assert probe().returncode==2


def test_native_start_plan_classifies_install_location_and_launch_agent_failures(tmp_path):
    import plistlib
    home = tmp_path / "home"
    bundle = home / "Applications/Attention.app"
    backend = bundle / "Contents/Resources/backend/attention-backend"
    backend.parent.mkdir(parents=True); backend.write_text("#!/bin/sh\n"); backend.chmod(0o700)
    main = tmp_path / "main.swift"
    main.write_text('''import Foundation
    do {
        _ = try BackgroundStartPlan.make(bundle:URL(fileURLWithPath:CommandLine.arguments[1]),root:URL(fileURLWithPath:CommandLine.arguments[2]),home:URL(fileURLWithPath:CommandLine.arguments[3]))
        print("ok")
    } catch LocalError.invalidInstallLocation {
        print("install")
    } catch LocalError.invalidLaunchAgent {
        print("launch-agent")
    } catch {
        print("other")
    }
    ''')
    binary = tmp_path / "start-classifier"
    result = subprocess.run(["/usr/bin/xcrun","swiftc",str(ROOT/"native/Settings.swift"),str(main),"-o",str(binary)],capture_output=True,text=True,timeout=90)
    assert result.returncode == 0, result.stderr
    runtime = home / ".attention"
    probe = lambda target=bundle: subprocess.run([str(binary),str(target),str(runtime),str(home)],capture_output=True,text=True,timeout=5)
    assert probe(tmp_path / "Attention.app").stdout.strip() == "install"
    plist = home / "Library/LaunchAgents/ai.attention.host.plist"; plist.parent.mkdir(parents=True)
    plist.write_bytes(plistlib.dumps({"Label":"ai.attention.host","ProgramArguments":[str(backend),"serve","--root-dir",str(runtime)]})); plist.chmod(0o644)
    assert probe().stdout.strip() == "launch-agent"


def test_native_background_local_state_reads_stop_marker_and_launch_agent(tmp_path):
    import json
    import plistlib
    import sqlite3
    home = tmp_path / "home"
    root = home / ".attention"
    database = root / "runtime/runtime.sqlite3"
    database.parent.mkdir(parents=True)
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value_json TEXT NOT NULL)")
        db.execute("INSERT INTO settings VALUES (?,?)", ("background_user_stopped", json.dumps({"stopped": True, "confirmed": True})))
    database.chmod(0o600)
    plist = home / "Library/LaunchAgents/ai.attention.host.plist"; plist.parent.mkdir(parents=True)
    plist.write_bytes(plistlib.dumps({"Label":"ai.attention.host"})); plist.chmod(0o600)
    main = tmp_path / "main.swift"
    main.write_text('''import Foundation
    let state = BackgroundLocalState.load(root:URL(fileURLWithPath:CommandLine.arguments[1]),home:URL(fileURLWithPath:CommandLine.arguments[2]))
    print("\\(state.stopState.stopped ? "stopped" : "running")|\\(state.stopState.confirmed ? "confirmed" : "pending")|\\(state.hasLaunchAgent ? "agent" : "no-agent")")
    ''')
    binary = tmp_path / "background-local-state"
    result = subprocess.run(["/usr/bin/xcrun","swiftc",str(ROOT/"native/Settings.swift"),str(main),"-o",str(binary)],capture_output=True,text=True,timeout=90)
    assert result.returncode == 0, result.stderr
    state = subprocess.run([str(binary),str(root),str(home)],capture_output=True,text=True,timeout=5)
    assert state.stdout.strip() == "stopped|confirmed|agent"


def test_native_external_link_requires_user_owned_frame_and_safe_invite(tmp_path):
    main = tmp_path / "main.swift"
    main.write_text('''import Foundation
let endpoint = ServiceEndpoint(origin:"http://127.0.0.1:8765",bootID:"fixture",capability:"private",pid:123,processIdentity:"owned")
let result = endpoint.allowsExternalLink(URL(string:CommandLine.arguments[1])!,from:URL(string:CommandLine.arguments[2])!,isMainFrame:CommandLine.arguments[3]=="yes",userActivated:CommandLine.arguments[4]=="yes")
exit(result ? 0 : 2)
''')
    binary = tmp_path / "link-policy"
    result = subprocess.run(["/usr/bin/xcrun","swiftc",str(ROOT/"native/Settings.swift"),str(main),"-o",str(binary)],capture_output=True,text=True,timeout=90)
    assert result.returncode == 0,result.stderr
    def probe(target, source="http://127.0.0.1:8765/", main="yes", activated="yes"):
        return subprocess.run([str(binary),target,source,main,activated],timeout=5).returncode
    assert probe("https://discord.gg/FJrfsAcnTR") == 0
    for target in ("javascript:alert(1)","file:///tmp/x","https://token@discord.gg/abc","https://discord.gg/abc?id=1","https://discord.gg/abc#id","http://discord.gg/abc","http://127.0.0.1:8765/private"):
        assert probe(target) == 2
    assert probe("https://discord.gg/abc",source="https://external.example/") == 2
    assert probe("https://discord.gg/abc",main="no") == 2
    assert probe("https://discord.gg/abc",activated="no") == 2


def test_native_update_plan_only_targets_stable_install_and_exact_version(tmp_path):
    home=tmp_path/'home';bundle=home/'Applications/Attention.app';script=bundle/'Contents/Resources/updater/bin/attention.js'
    script.parent.mkdir(parents=True);script.write_text('// fixture')
    node=tmp_path/'node';node.write_text('#!/bin/sh\n');node.chmod(0o700)
    main=tmp_path/'main.swift'
    main.write_text('''import Foundation
    do {
        let plan=try UpdateLaunchPlan.make(bundle:URL(fileURLWithPath:CommandLine.arguments[1]),root:URL(fileURLWithPath:CommandLine.arguments[2]),home:URL(fileURLWithPath:CommandLine.arguments[3]),node:URL(fileURLWithPath:CommandLine.arguments[4]),version:CommandLine.arguments[5])
        print(plan.arguments.joined(separator:"|"))
    } catch {exit(2)}
    ''')
    binary=tmp_path/'update-policy'
    subprocess.run(['/usr/bin/xcrun','swiftc',str(ROOT/'native/Settings.swift'),str(main),'-o',str(binary)],check=True,capture_output=True,text=True,timeout=90)
    def probe(version='0.2.0',target=bundle):return subprocess.run([str(binary),str(target),str(home/'.attention'),str(home),str(node),version],capture_output=True,text=True,timeout=5)
    assert '|update|--from-app|' in probe().stdout
    # Downloading reports progress for the page; installing is a separate run when the user restarts.
    assert probe().stdout.strip().endswith('|--download|--progress')
    for version in ('0.2.0;rm','v0.2.0','1.2','01.2.3'):assert probe(version).returncode==2
    assert probe(target=tmp_path/'Attention.app').returncode==2


def test_build_entry_points_do_not_install_launch_agent(tmp_path):
    script = ROOT / "scripts/build_app.py"
    assert script.exists(), "Relocatable native package builder is not implemented"
    result = subprocess.run([sys.executable, str(script), "--help"], cwd=tmp_path, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert "--output" in result.stdout
    assert list(tmp_path.iterdir()) == []


def _compile_settings_probe(tmp_path, name, body):
    main = tmp_path / f"{name}-src" / "main.swift"   # only main.swift may hold top-level code
    main.parent.mkdir()
    main.write_text("import Foundation\n" + body)
    binary = tmp_path / name
    result = subprocess.run(["/usr/bin/xcrun", "swiftc", str(ROOT / "native/Settings.swift"), str(main), "-o", str(binary)],
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    return binary


def _fake_app(home, name):
    bundle = home / "Applications" / name
    backend = bundle / "Contents/Resources/backend/attention-backend"
    backend.parent.mkdir(parents=True)
    backend.write_text("#!/bin/sh\n")
    backend.chmod(0o700)
    return bundle, backend


def test_native_channel_from_info(tmp_path):
    binary = _compile_settings_probe(tmp_path, "channel-info", '''
print(AppChannel.from(info: nil).serviceLabel)
print(AppChannel.from(info: ["AttentionChannel": "dev"]).serviceLabel)
print(AppChannel.from(info: ["AttentionChannel": "beta"]).serviceLabel)
print(AppChannel.dev.runtimeRoot(home: URL(fileURLWithPath: "/h")).path)
print(AppChannel.stable.runtimeRoot(home: URL(fileURLWithPath: "/h")).path)
''')
    out = subprocess.run([str(binary)], capture_output=True, text=True, timeout=5).stdout.split()
    # The Mac app and the backend must agree on each channel's service and data folder.
    from pathlib import Path
    from attention.channel import default_root, service_label
    home = Path("/h")
    assert out == [service_label("stable"), service_label("dev"), service_label("stable"),
                   str(default_root("dev", home)), str(default_root("stable", home))]


def test_native_dev_start_plan_uses_dev_label_and_root(tmp_path):
    import plistlib
    home = tmp_path / "home"
    bundle, backend = _fake_app(home, "Attention Dev.app")
    binary = _compile_settings_probe(tmp_path, "dev-start", '''
do {
    let plan = try BackgroundStartPlan.make(bundle: URL(fileURLWithPath: CommandLine.arguments[1]), root: URL(fileURLWithPath: CommandLine.arguments[2]),
                                            home: URL(fileURLWithPath: CommandLine.arguments[3]), channel: .dev)
    print(plan.arguments.joined(separator: "|"))
} catch { exit(2) }
''')
    probe = lambda root: subprocess.run([str(binary), str(bundle), str(root), str(home)], capture_output=True, text=True, timeout=5)
    first = probe(home / ".attention-dev")
    assert first.stdout.startswith("install|--root-dir") and ".attention-dev" in first.stdout
    assert probe(home / ".attention").returncode == 2
    plist = home / "Library/LaunchAgents/ai.attention.host.dev.plist"
    plist.parent.mkdir(parents=True)
    plist.write_bytes(plistlib.dumps({"Label": "ai.attention.host.dev",
                                      "ProgramArguments": [str(backend), "serve", "--root-dir", str(home / ".attention-dev")]}))
    plist.chmod(0o600)
    again = probe(home / ".attention-dev")
    assert again.stdout.startswith("kickstart|") and again.stdout.rstrip().endswith("/ai.attention.host.dev")


def test_native_service_owner_ignores_other_channel(tmp_path):
    import plistlib
    home = tmp_path / "home"
    stable, stable_backend = _fake_app(home, "Attention.app")
    dev, _ = _fake_app(home, "Attention Dev.app")
    copy, _ = _fake_app(home, "Attention 2.app")
    plist = home / "Library/LaunchAgents/ai.attention.host.plist"
    plist.parent.mkdir(parents=True)
    plist.write_bytes(plistlib.dumps({"Label": "ai.attention.host",
                                      "ProgramArguments": [str(stable_backend), "serve", "--root-dir", str(home / ".attention")]}))
    plist.chmod(0o600)
    binary = _compile_settings_probe(tmp_path, "owner", '''
let channel: AppChannel = CommandLine.arguments[3] == "dev" ? .dev : .stable
let owner = serviceOwnerBundle(bundle: URL(fileURLWithPath: CommandLine.arguments[1]), home: URL(fileURLWithPath: CommandLine.arguments[2]), channel: channel)
print(owner?.path ?? "nil")
''')
    probe = lambda bundle, channel: subprocess.run([str(binary), str(bundle), str(home), channel], capture_output=True, text=True, timeout=5).stdout.strip()
    assert probe(dev, "dev") == "nil"
    assert probe(copy, "stable").endswith("/Attention.app")


def test_native_update_plan_refuses_dev_channel(tmp_path):
    home = tmp_path / "home"
    bundle = home / "Applications/Attention Dev.app"
    script = bundle / "Contents/Resources/updater/bin/attention.js"
    script.parent.mkdir(parents=True)
    script.write_text("// fixture")
    node = tmp_path / "node"
    node.write_text("#!/bin/sh\n")
    node.chmod(0o700)
    binary = _compile_settings_probe(tmp_path, "dev-update", '''
let channel: AppChannel = CommandLine.arguments[5] == "dev" ? .dev : .stable
do {
    let plan = try UpdateLaunchPlan.make(bundle: URL(fileURLWithPath: CommandLine.arguments[1]), root: URL(fileURLWithPath: CommandLine.arguments[2]),
                                         home: URL(fileURLWithPath: CommandLine.arguments[3]), node: URL(fileURLWithPath: CommandLine.arguments[4]),
                                         version: "0.2.0", channel: channel)
    print(plan.arguments.joined(separator: "|"))
} catch { exit(2) }
''')
    probe = lambda root, channel: subprocess.run([str(binary), str(bundle), str(root), str(home), str(node), channel], capture_output=True, text=True, timeout=5)
    assert probe(home / ".attention-dev", "dev").returncode == 2
    assert probe(home / ".attention", "stable").returncode == 0   # the same bundle path on stable still plans an update


def test_native_channel_brands_window_titles(tmp_path):
    binary = _compile_settings_probe(tmp_path, "brand", '''
print(AppChannel.stable.brand("Attention · 工作窗口"))
print(AppChannel.dev.brand("Attention · 工作窗口"))
print(AppChannel.dev.brand("Attention · Work window"))
''')
    out = subprocess.run([str(binary)], capture_output=True, text=True, timeout=5).stdout.splitlines()
    assert out == ["Attention · 工作窗口", "Attention Dev · 工作窗口", "Attention Dev · Work window"]


def test_menu_bar_icon_has_no_tooltip():
    """macOS can miss the pointer leaving the menu bar icon; every status poll that set the tooltip then popped it up
    again wherever the pointer was. The menu's first line says the same words."""
    root = Path(__file__).parents[1]
    for source in (root / "native").glob("*.swift"):
        assert "toolTip" not in source.read_text(encoding="utf-8"), source.name
    status = (root / "native/StatusItem.swift").read_text(encoding="utf-8")
    assert "self.statusLine.title = text" in status
    assert "setAccessibilityLabel(name + text)" in status   # a screen reader still hears the state on the icon
