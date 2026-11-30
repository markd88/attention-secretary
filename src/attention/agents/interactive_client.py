"""Terminal-side interactive launcher; secrets remain in memory and child environment."""
import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def private_read(path):
    path = Path(path)
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError("Private launcher references cannot be symlinks")
    info = path.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > 16384:
        raise ValueError("Private launcher reference has invalid ownership")
    return json.loads(path.read_text())


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--ticket", type=Path, required=True)
    parser.add_argument("--print-prompt", help="Non-interactive continuation for explicit isolated verification")
    args = parser.parse_args(argv)
    ticket = private_read(args.ticket)
    endpoint = private_read(ticket["endpoint_file"])
    origin = endpoint["origin"]
    parsed = urlparse(origin)
    if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port
            or parsed.username or parsed.password or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
        raise ValueError("Interactive endpoint must be local loopback")

    def call(route, body):
        request = Request(origin.rstrip("/") + "/v1/interactive/" + route,
                          data=json.dumps(body).encode(), method="POST",
                          headers={"Authorization": "Bearer " + ticket["token"], "Content-Type": "application/json"})
        with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=10) as response:
            return json.loads(response.read(1024 * 1024))

    process, started, code = None, False, 1
    try:
        spec = call("start", {"launcher_pid": os.getpid()})
        started = True
        command = spec["argv"]
        if args.print_prompt is not None:
            command = [*command, "-p"]
        process = subprocess.Popen(
            command, cwd=spec["cwd"], env=spec["env"], start_new_session=True,
            stdin=subprocess.PIPE if args.print_prompt is not None else None,
        )
        call("started", {"pid": process.pid})
        if args.print_prompt is not None:
            process.communicate(args.print_prompt.encode())
            code = process.returncode
        else:
            code = process.wait()
        return code
    except (OSError, ValueError):
        print("The owned interactive session could not continue. Check the secretary connection.", file=sys.stderr)
        return 2
    finally:
        if process is not None and process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=5)
        if started:
            try:
                call("finish", {"exit_code": code})
            except (OSError, ValueError):
                print("Host acknowledgement is pending; owned-process recovery will reconcile the session.", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
