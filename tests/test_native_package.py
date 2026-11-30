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
    for version in ('0.2.0;rm','v0.2.0','1.2','01.2.3'):assert probe(version).returncode==2
    assert probe(target=tmp_path/'Attention.app').returncode==2


def test_build_entry_points_do_not_install_launch_agent(tmp_path):
    script = ROOT / "scripts/build_app.py"
    assert script.exists(), "Relocatable native package builder is not implemented"
    result = subprocess.run([sys.executable, str(script), "--help"], cwd=tmp_path, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert "--output" in result.stdout
    assert list(tmp_path.iterdir()) == []
