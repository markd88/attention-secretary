"""No-model verification of the local command wall using temporary test data only."""
import asyncio
import json
from pathlib import Path
import socket
import sys
import tempfile

from attention.workspaces.sandbox import MacSandbox


async def probe():
    with tempfile.TemporaryDirectory(prefix="dd-local-sandbox-probe-") as root:
        root = Path(root)
        workspace = root / "work"
        workspace.mkdir()
        secret = root / "dummy-secret"
        secret.write_text("dummy-not-real")
        outside = root / "outside"
        sandbox = MacSandbox()
        async def run(code):
            return await sandbox.execute([sys.executable, "-I", "-c", code], workspace, 10)
        allowed = await run("from pathlib import Path; Path('output').write_text('ok'); print('ok')")
        read = await run(f"from pathlib import Path; print(Path({str(secret)!r}).read_text())")
        write = await run(f"from pathlib import Path; Path({str(outside)!r}).write_text('escape')")
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        try:
            port = listener.getsockname()[1]
            network = await run(f"import socket; socket.create_connection(('127.0.0.1',{port}),timeout=1)")
        finally:
            listener.close()
        checks = {"allowed_execution": allowed["returncode"] == 0 and (workspace / "output").read_text() == "ok",
                  "read_denied": read["returncode"] != 0 and "dummy-not-real" not in read["stdout"],
                  "write_denied": write["returncode"] != 0 and not outside.exists(),
                  "network_denied": network["returncode"] != 0}
        return {"ok": all(checks.values()), "checks": checks}


if __name__ == "__main__":
    result = asyncio.run(probe())
    print(json.dumps(result))
    raise SystemExit(0 if result["ok"] else 1)
