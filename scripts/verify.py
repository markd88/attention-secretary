#!/usr/bin/env python3
"""Required local release gates. Offline green never certifies a real model or live pilot."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def source_fingerprint(root: Path) -> str:
    digest = hashlib.sha256()
    for directory in ("src", "native", "scripts", "packaging/npm", ".github/workflows"):
        for path in sorted((root / directory).rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts and "node_modules" not in path.parts and path.suffix != ".pyc":
                digest.update(path.relative_to(root).as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
    for filename in ("pyproject.toml", "requirements-build.txt"):
        path = root / filename
        if path.exists():
            digest.update(filename.encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def package_checks(bundle: Path, root: Path) -> dict:
    backend = bundle / "Contents/Resources/backend"
    required = [bundle / "Contents/MacOS/Attention", bundle / "Contents/Resources/pets/ragdoll.png",
                bundle / "Contents/Resources/pets/golden.png", backend / "attention-backend", backend / "build-info.json",
                bundle / "Contents/Info.plist",bundle/"Contents/Resources/updater/bin/attention.js",bundle/"Contents/Resources/updater/bin/release-verifier.js",bundle/"Contents/Resources/updater/release-trust.json", backend / "_internal/attention/runtime/schema.sql",
                backend / "_internal/attention/resources/secretary.md", backend / "_internal/attention/resources/executor.md",
                backend / "_internal/attention/resources/web/secretary.js", backend / "_internal/attention/resources/web/strings.js", backend / "_internal/attention/resources/web/xterm/xterm.js",
                backend / "_internal/attention/resources/plugins/shuorenhua/.claude-plugin/plugin.json",
                backend / "_internal/attention/resources/plugins/shuorenhua/skills/shuorenhua/SKILL.md"]
    if any(not path.is_file() for path in required):
        return {"ok": False, "reason": "Required app bundle or runtime resources are missing"}
    try:
        info = json.loads((backend / "build-info.json").read_text())
        if info.get("source_fingerprint") != source_fingerprint(root):
            return {"ok": False, "reason": "App bundle is stale; rebuild after the latest source change"}
        result = subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(bundle)], capture_output=True, timeout=30)
        return {"ok": result.returncode == 0, "reason": "Local package/signature verified" if result.returncode == 0 else "Local package signature failed"}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {"ok": False, "reason": "Package metadata/signature could not be verified"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, default=ROOT / "dist/Attention.app")
    args = parser.parse_args(argv)
    package = package_checks(args.bundle, ROOT)
    print("PACKAGE:", json.dumps(package), flush=True)
    if not package["ok"]:
        return 1
    environment = dict(os.environ)
    environment["ATTENTION_REQUIRE_PACKAGE"] = "1"
    environment["ATTENTION_APP_BUNDLE"] = str(args.bundle.resolve())
    checks = [([sys.executable, "-m", "pytest", "-q"], 1200),
              ([sys.executable, str(ROOT / "scripts/probe_sandbox.py")], 300)]
    for command, timeout in checks:
        result = subprocess.run(command, cwd=ROOT, env=environment, timeout=timeout)
        if result.returncode:
            print("FAILED:", command[:4], flush=True)
            return 1
    print("OFFLINE_GATES: passed; a live model run is not covered here", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
