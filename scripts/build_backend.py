#!/usr/bin/env python3
"""Bundle the pinned Python runtime and app-owned resources."""
import argparse
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
CHANNELS = ("stable", "dev")


def prepare_sources(root: Path, work: Path, channel: str) -> Path:
    """The source tree PyInstaller bundles. Stable bundles the repository as is; dev bundles a copy whose channel
    line says "dev", so the repository itself always stays stable."""
    if channel not in CHANNELS:
        raise ValueError(f"Unknown channel: {channel!r}")
    if channel == "stable":
        return root / "src"
    copy = work / "src"
    shutil.copytree(root / "src", copy, ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"))
    module = copy / "attention/channel.py"
    text, count = re.subn(r'^CHANNEL = "stable"$', 'CHANNEL = "dev"', module.read_text(), flags=re.MULTILINE)
    if count != 1:
        raise ValueError("attention/channel.py has no single `CHANNEL = \"stable\"` line to rewrite")
    module.write_text(text)
    return copy


def bundled_channel(package: Path) -> str:
    """The CHANNEL a built backend really carries, read from the frozen code itself, not from build-info.json."""
    import dis
    from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader
    executable = package / "attention-backend"
    if not executable.is_file():
        raise ValueError(f"No built backend in {package}")
    with tempfile.TemporaryDirectory(prefix="attention-channel-check-") as temporary:
        archive = Path(temporary) / "PYZ.pyz"
        archive.write_bytes(CArchiveReader(str(executable)).extract("PYZ.pyz"))
        code = ZlibArchiveReader(str(archive)).extract("attention.channel")
    previous = None
    for instruction in dis.get_instructions(code):
        if instruction.opname == "STORE_NAME" and instruction.argval == "CHANNEL" and previous is not None:
            return previous.argval
        previous = instruction
    raise ValueError("The built backend has no CHANNEL")


def build(output: Path, channel: str = "stable") -> Path:
    if sys.version_info[:3] != (3, 12, 8):
        raise ValueError("Local release build requires the pinned Python 3.12.8 runtime")
    if version("pyinstaller") != "6.16.0":
        raise ValueError("Local release build requires PyInstaller 6.16.0")
    output = output.absolute()
    if output.exists() or output.is_symlink():
        raise ValueError("Backend output already exists; choose a fresh destination")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="attention-backend-build-", dir=output.parent) as temporary:
        work = Path(temporary)
        src = prepare_sources(ROOT, work, channel)
        args = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir", "--name", "attention-backend",
                "--paths", str(src), "--distpath", str(work / "dist"), "--workpath", str(work / "work"), "--specpath", str(work),
                "--add-data", str(src / "attention/resources") + ":attention/resources",
                "--add-data", str(src / "attention/runtime/schema.sql") + ":attention/runtime",
                "--add-data", str(src / "attention/runtime/secretary.sql") + ":attention/runtime",
                "--hidden-import", "calendar", "--hidden-import", "fcntl", "--hidden-import", "attention.daemon",
                "--hidden-import", "attention.agents.mcp_stdio", "--hidden-import", "attention.agents.hook_bridge",
                str(src / "attention/cli.py")]
        env = {name: os.environ[name] for name in ("PATH", "HOME", "LANG", "TMPDIR") if name in os.environ}
        subprocess.run(args, cwd=ROOT, env=env, check=True)
        package = work / "dist/attention-backend"
        from verify import source_fingerprint
        from attention.runtime.store import SCHEMA_VERSION
        info = {"runtime_schema_max": SCHEMA_VERSION, "python": platform.python_version(), "architecture": platform.machine(), "source_fingerprint": source_fingerprint(ROOT),
                "dependencies": {name: version(name) for name in ("pyinstaller", "pyinstaller-hooks-contrib", "fastapi", "starlette", "pydantic", "uvicorn")},
                "inference_started": False, "launch_agent_installed": False}
        if channel != "stable":
            info["channel"] = channel  # stable build-info stays exactly as before
        (package / "build-info.json").write_text(json.dumps(info, indent=2) + "\n")
        if bundled_channel(package) != channel:  # PyInstaller bundled some other copy of the sources
            raise ValueError(f"The built backend is not {channel}")
        os.rename(package, output)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--channel", choices=CHANNELS, default="stable", help="dev: the Attention Dev backend")
    args = parser.parse_args()
    print(build(args.output, args.channel))


if __name__ == "__main__":
    main()
