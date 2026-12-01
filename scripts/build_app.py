#!/usr/bin/env python3
"""Build an ad-hoc-signed local Mac app. Never install or start a background job."""
import argparse
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from build_backend import build as build_backend

ROOT = Path(__file__).resolve().parents[1]


def build(output: Path, backend: Path | None = None) -> Path:
    output = output.absolute()
    if output.exists() or output.is_symlink():
        raise ValueError("App output already exists; choose a fresh destination")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="attention-build-", dir=output.parent) as temporary:
        app = Path(temporary) / "Attention.app"
        contents = app / "Contents"
        executable = contents / "MacOS/Attention"
        executable.parent.mkdir(parents=True)
        resources = contents / "Resources"
        resources.mkdir()
        # One version everywhere: attention.__version__ is stamped into the app bundle.
        version = re.search(r'__version__ = "([^"]+)"', (ROOT / "src/attention/__init__.py").read_text()).group(1)
        plist = re.sub(r"(<key>CFBundleShortVersionString</key><string>)[^<]*(</string>)", rf"\g<1>{version}\g<2>",
                       (ROOT / "native/Info.plist").read_text())
        (contents / "Info.plist").write_text(plist)
        shutil.copytree(ROOT / "native/pets", resources / "pets")
        for name in ("AppIcon.icns", "MenuMark.png", "Logo.png"):  # the A logo: app icon, menu bar mark, pages
            shutil.copy2(ROOT / "native/branding" / name, resources / name)
        updater=resources/"updater"
        (updater/"bin").mkdir(parents=True)
        for name in ("attention.js","release-verifier.js"):
            shutil.copy2(ROOT/"packaging/npm/bin"/name,updater/"bin"/name)
        for name in ("package.json","release-trust.json"):
            shutil.copy2(ROOT/"packaging/npm"/name,updater/name)
        if backend:
            shutil.copytree(backend.resolve(), resources / "backend")
        else:
            build_backend(resources / "backend")
        sources = [ROOT / "native" / file for file in ("Strings.swift", "Settings.swift", "ServiceClient.swift", "WorkWindow.swift", "Pet.swift", "StatusItem.swift", "main.swift")]
        # Build for the oldest macOS Info.plist promises, not for the machine that happens to build it.
        minimum = re.search(r"<key>LSMinimumSystemVersion</key><string>([0-9.]+)</string>", (ROOT / "native/Info.plist").read_text()).group(1)
        target = f"{'arm64' if os.uname().machine == 'arm64' else 'x86_64'}-apple-macos{minimum}"
        subprocess.run(["/usr/bin/xcrun", "swiftc", "-O", "-target", target, "-framework", "AppKit", "-framework", "WebKit", "-framework", "UserNotifications", *map(str, sources), "-o", str(executable)], cwd=ROOT, check=True)
        # Claude Code's hook for Attention's terminals: a tiny program, so a hook doesn't start the whole backend.
        subprocess.run(["/usr/bin/xcrun", "swiftc", "-O", "-target", target, str(ROOT / "native/hook/main.swift"),
                        "-o", str(executable.parent / "attention-hook")], cwd=ROOT, check=True)
        subprocess.run(["/usr/bin/codesign", "--force", "--deep", "--sign", "-", str(app)], check=True)
        subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)], check=True)
        os.rename(app, output)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist/Attention.app")
    parser.add_argument("--backend", type=Path, help="Reuse an existing built backend without rebuilding Python")
    args = parser.parse_args()
    print(build(args.output, args.backend))


if __name__ == "__main__":
    main()
