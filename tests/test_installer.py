"""The `attention` installer refuses anything that doesn't match the release's published checksums."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def release(tmp_path):
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    app = tmp_path / "Attention.app" / "Contents" / "MacOS"
    app.mkdir(parents=True)
    (app / "Attention").write_text("#!/bin/sh\n")
    subprocess.run(["/usr/bin/codesign", "--force", "--deep", "--sign", "-", str(tmp_path / "Attention.app")], check=True, capture_output=True)
    subprocess.run(["/usr/bin/ditto", "-c", "-k", "--keepParent", "Attention.app", "Attention-0.1.0-macos-arm64.zip"], cwd=tmp_path, check=True)
    sums = subprocess.run(["/usr/bin/shasum", "-a", "256", "Attention-0.1.0-macos-arm64.zip"], cwd=tmp_path, check=True, capture_output=True, text=True).stdout
    (tmp_path / "SHA256SUMS").write_text(sums)
    tampered = (tmp_path / "Attention-0.1.0-macos-arm64.zip").read_bytes() + b"x"
    (tmp_path / "tampered-macos-arm64.zip").write_bytes(tampered)
    # Generate ephemeral fixture keys only, never change bundled production trust.
    script="""
const fs=require('fs'),path=require('path'),crypto=require('crypto');
const dir=process.argv[1],{publicKey,privateKey}=crypto.generateKeyPairSync('rsa',{modulusLength:3072});
const keyFile=path.join(dir,'test-private.pem');fs.writeFileSync(keyFile,privateKey.export({type:'pkcs8',format:'pem'}),{mode:0o600});
const name='Attention-0.1.0-macos-'+(process.arch==='arm64'?'arm64':'x86_64')+'.zip';
const bytes=fs.readFileSync(path.join(dir,'Attention-0.1.0-macos-arm64.zip'));
const hash=crypto.createHash('sha256').update(bytes).digest('hex');
const manifest=Buffer.from(JSON.stringify({schema:1,key_id:'test-v1',version:'0.1.0',artifacts:[{name,architecture:process.arch==='arm64'?'arm64':'x86_64',sha256:hash,bytes:bytes.length}]}));
fs.writeFileSync(path.join(dir,'release-manifest.json'),manifest);fs.writeFileSync(path.join(dir,'release-manifest.sig'),crypto.sign('sha256',manifest,{key:privateKey,padding:crypto.constants.RSA_PKCS1_PSS_PADDING,saltLength:32}));
fs.writeFileSync(path.join(dir,'SHA256SUMS'),hash+'  '+name+'\\n');
fs.writeFileSync(path.join(dir,'test-trust.json'),JSON.stringify({schema:1,keys:{'test-v1':{public_key:publicKey.export({type:'spki',format:'pem'}).toString(),min_version:'0.1.0',max_version:'0.1.0'}}}));
"""
    subprocess.run(["node","-e",script,str(tmp_path)],check=True,capture_output=True,text=True,timeout=30)
    return tmp_path


def download(folder, mode, language="zh"):
    import os
    return subprocess.run(["node", str(ROOT / "tests/js/installer_download.js"), str(folder), mode], capture_output=True, text=True,
                          timeout=60, env={**os.environ, "ATTENTION_LANG": language})


def test_release_signature_and_rotation_are_fail_closed():
    subprocess.run(["node",str(ROOT/"tests/js/release_signature.js")],check=True,capture_output=True,text=True,timeout=30)


def test_release_without_independent_signature_is_refused(release):
    result=download(release,"nosignature")
    assert result.returncode!=0 and "独立签名清单" in result.stderr and "UNPACKED" not in result.stdout


def test_interrupted_transaction_recovers_only_matching_bundles():
    if not shutil.which("node"):
        pytest.skip("node not installed")
    result = subprocess.run(["node",str(ROOT/"tests/js/installer_recover.js")],capture_output=True,text=True,timeout=15)
    assert result.returncode == 0,result.stdout+result.stderr


def test_install_lock_excludes_live_owner_and_releases_after_kill():
    if not shutil.which("node"):
        pytest.skip("node not installed")
    result = subprocess.run(["node",str(ROOT/"tests/js/installer_lock.js")],capture_output=True,text=True,timeout=15)
    assert result.returncode == 0,result.stdout+result.stderr


def test_rollback_uses_verified_transaction_and_preserves_previous_copy():
    if not shutil.which("node"):
        pytest.skip("node not installed")
    result = subprocess.run(["node",str(ROOT/"tests/js/installer_rollback.js")],capture_output=True,text=True,timeout=15)
    assert result.returncode == 0,result.stdout+result.stderr


def test_installer_start_requires_fresh_verified_service_before_open():
    if not shutil.which("node"):
        pytest.skip("node not installed")
    result = subprocess.run(["node",str(ROOT/"tests/js/installer_start.js")],capture_output=True,text=True,timeout=15)
    assert result.returncode == 0,result.stdout+result.stderr


def test_installer_transaction_faults_preserve_old_bundle():
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    result=subprocess.run(["node",str(ROOT/"tests/js/installer_transaction.js")],capture_output=True,text=True,timeout=15)
    assert result.returncode==0,result.stderr



def test_endpoint_private_ownership_loopback_and_redirect_rejection():
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    result=subprocess.run(["node",str(ROOT/"tests/js/installer_endpoint.js")],capture_output=True,text=True,timeout=15)
    assert result.returncode==0,result.stderr


def test_network_url_redirect_size_and_timeout_are_bounded():
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    result=subprocess.run(["node",str(ROOT/"tests/js/installer_network.js")],capture_output=True,text=True,timeout=15)
    assert result.returncode==0,result.stderr


def test_matching_checksum_installs(release):
    result = download(release, "good")
    assert result.returncode == 0 and "校验通过" in result.stdout and "UNPACKED" in result.stdout


def test_tampered_download_is_refused(release):
    result = download(release, "tampered")
    assert result.returncode != 0 and "校验值对不上" in result.stderr and "UNPACKED" not in result.stdout


def test_release_without_checksums_is_refused(release):
    result = download(release, "nosums")
    assert result.returncode != 0 and "SHA256SUMS" in result.stderr


def test_messages_follow_the_language(release):
    result = download(release, "tampered", language="en")
    assert result.returncode != 0 and "doesn't match the release's checksum" in result.stderr


def test_installer_updates_the_copy_the_service_runs():
    if not shutil.which("node"):
        pytest.skip("node not installed")
    result = subprocess.run(["node",str(ROOT/"tests/js/installer_copies.js")],capture_output=True,text=True,timeout=15)
    assert result.returncode == 0,result.stdout+result.stderr


def test_a_second_copy_of_the_app_sends_the_user_to_the_one_in_use():
    settings = (ROOT/"native/Settings.swift").read_text()
    main = (ROOT/"native/main.swift").read_text()
    assert "func serviceOwnerBundle(" in settings
    launch = main.split("func applicationDidFinishLaunching", 1)[1]
    assert launch.index("serviceOwnerBundle(") < launch.index("AppSettings()")   # before anything starts
    assert "exit(0)" in launch.split("AppSettings()", 1)[0]                     # no quit prompt, no service stop


def test_installer_mentions_a_newer_attention_command():
    result = subprocess.run(["node",str(ROOT/"tests/js/installer_cli_hint.js")],capture_output=True,text=True,timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr


def test_installer_restarts_the_old_window_app_after_an_update():
    result = subprocess.run(["node",str(ROOT/"tests/js/installer_window.js")],capture_output=True,text=True,timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr


def test_download_reports_progress_against_the_signed_size(release):
    """The app shows a progress bar while the new version downloads in the background."""
    result = download(release, "progress")
    assert result.returncode == 0, result.stderr
    assert "PROGRESS ok" in result.stdout


def test_restart_to_update_installs_only_the_verified_download(release, tmp_path):
    result = subprocess.run(["node", str(ROOT / "tests/js/installer_downloaded.js"), str(release / "Attention.app"), str(tmp_path / "scratch")],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_automatic_install_waits_until_the_secretary_is_idle(tmp_path):
    """User feedback 2026-12-08: after the download, install by itself as soon as the secretary is idle."""
    import os
    if not shutil.which("node"):
        pytest.skip("node not installed")
    home = tmp_path.resolve() / "home"
    home.mkdir()
    result = subprocess.run(["node", str(ROOT / "tests/js/installer_wait_idle.js")], capture_output=True, text=True,
                            timeout=60, env={**os.environ, "HOME": str(home)})
    assert result.returncode == 0, result.stdout + result.stderr
