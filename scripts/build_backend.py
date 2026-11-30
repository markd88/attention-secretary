#!/usr/bin/env python3
"""Bundle the pinned Python runtime and app-owned resources."""
import argparse
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def build(output: Path) -> Path:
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
        args = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir", "--name", "attention-backend",
                "--paths", str(ROOT / "src"), "--distpath", str(work / "dist"), "--workpath", str(work / "work"), "--specpath", str(work),
                "--add-data", str(ROOT / "src/attention/resources") + ":attention/resources",
                "--add-data", str(ROOT / "src/attention/runtime/schema.sql") + ":attention/runtime",
                "--add-data", str(ROOT / "src/attention/runtime/secretary.sql") + ":attention/runtime",
                "--hidden-import", "calendar", "--hidden-import", "fcntl", "--hidden-import", "attention.daemon",
                "--hidden-import", "attention.agents.mcp_stdio", "--hidden-import", "attention.agents.hook_bridge",
                str(ROOT / "src/attention/cli.py")]
        env = {name: os.environ[name] for name in ("PATH", "HOME", "LANG", "TMPDIR") if name in os.environ}
        subprocess.run(args, cwd=ROOT, env=env, check=True)
        package = work / "dist/attention-backend"
        from verify import source_fingerprint
        from attention.runtime.store import SCHEMA_VERSION
        info = {"runtime_schema_max": SCHEMA_VERSION, "python": platform.python_version(), "architecture": platform.machine(), "source_fingerprint": source_fingerprint(ROOT),
                "dependencies": {name: version(name) for name in ("pyinstaller", "pyinstaller-hooks-contrib", "fastapi", "starlette", "pydantic", "uvicorn")},
                "inference_started": False, "launch_agent_installed": False}
        (package / "build-info.json").write_text(json.dumps(info, indent=2) + "\n")
        os.rename(package, output)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(build(args.output))


if __name__ == "__main__":
    main()
