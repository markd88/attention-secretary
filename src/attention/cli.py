"""Local entry points. Discovery/build never starts an agent or installs a service."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from attention.config import RuntimePaths
from attention.contracts import ActorContext, RuntimeSettings
from attention.diagnostics import diagnose


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="attention-app")
    commands = parser.add_subparsers(dest="command", required=True)
    doctor = commands.add_parser("doctor", help="Inspect local CLI capabilities without model calls")
    doctor.add_argument("--json", action="store_true", help="Output a machine-readable report")
    doctor.add_argument("--cli-path", type=Path, help="Inspect an explicitly selected executable")
    for name in ("serve", "stop", "install"):
        command = commands.add_parser(name)
        command.add_argument("--root-dir", type=Path, default=Path.home() / ".attention")
        if name in {"serve", "install"}:
            command.add_argument("--profile-file", type=Path)
            command.add_argument("--enable-model", action="store_true", help="Explicitly allow model work for previously approved goals")
        if name == "stop":
            command.add_argument("--wait",action="store_true",help="Confirm exact Host and owned processes stopped")
        if name == "install":
            command.add_argument("--confirm-install", action="store_true")
    check = commands.add_parser("check", help="Can the user's Claude Code run the secretary? Plain-language report")
    check.add_argument("--root-dir", type=Path, default=Path.home() / ".attention")
    check.add_argument("--model", action="store_true", help="Also make one tiny real model call")
    check.add_argument("--json", action="store_true")
    mcp = commands.add_parser("mcp-stdio")
    mcp.add_argument("--context", type=Path, required=True)
    reporter = commands.add_parser("reporter", help="Scoped execution reporting tools and lifecycle hooks")
    reporter.add_argument("--config", type=Path, required=True)
    reporter.add_argument("--mode", choices=["mcp", "hook", "flush"], default="mcp")
    reporter.add_argument("--tool", choices=["claude", "cursor", "gemini"], default="claude")
    interactive = commands.add_parser("interactive", help="Open a user-approved owned execution session")
    interactive.add_argument("--ticket", type=Path, required=True)
    interactive.add_argument("--print-prompt")
    terminal_hook = commands.add_parser("terminal-hook", help="Internal bounded terminal hook ingress")
    terminal_hook.add_argument("--hook-file", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "terminal-hook":
        from attention.agents.terminal_hook import main as hook_main
        return hook_main(args.hook_file)

    if args.command == "doctor":
        report = diagnose(args.cli_path)
        if args.json:
            print(report.model_dump_json())
        else:
            print(f"Claude Code: {report.cli_version or 'unavailable'}")
            for blocker in report.blockers:
                print(f"Not verified: {blocker}")
        return 0 if report.cli_version and report.stream_json_supported else 2
    if args.command == "check":
        from attention.agents.preflight import Preflight
        from attention.agents.user_claude import UserClaude
        from attention import i18n
        from attention.i18n import tr
        i18n._language = i18n.system_language()
        report = Preflight(UserClaude(), RuntimePaths(root_dir=args.root_dir.resolve()).workspace_root()).check(call_model=args.model)
        if args.json:
            print(json.dumps(report, ensure_ascii=False))
        else:
            for item in report["checks"]:
                mark = "✓" if item["ok"] and item["level"] == "ok" else ("!" if item["ok"] else "✗")
                print(f"{mark} {item['label']}" + (f"：{item['detail']}" if item["detail"] else ""))
                if item["fix"] and (not item["ok"] or item["level"] == "warning"):
                    print(f"  → {item['fix']}")
            print(tr("可以启动秘书。") if report["ok"] else tr("秘书还不能启动。"))
        return 0 if report["ok"] else 2
    if args.command == "mcp-stdio":
        from attention.agents.mcp_stdio import serve
        return serve(args.context)
    if args.command == "reporter":
        from attention.agents.report_client import main as report_main
        return report_main(["--config", str(args.config), "--mode", args.mode, "--tool", args.tool])
    if args.command == "interactive":
        from attention.agents.interactive_client import main as interactive_main
        options = ["--ticket", str(args.ticket)]
        if args.print_prompt is not None:
            options.extend(["--print-prompt", args.print_prompt])
        return interactive_main(options)
    from attention import daemon
    paths = RuntimePaths(root_dir=args.root_dir.resolve())
    try:
        if args.command == "stop":
            if args.wait:daemon.stop_confirmed(paths)
            else:daemon.stop(paths)
            return 0
        profile = None
        if args.profile_file:
            from attention.agents.profile import ProfileResolver
            profile = ProfileResolver().load_file(args.profile_file, ActorContext(kind="user", actor_id="cli"))
        if args.command == "install":
            if not getattr(sys, "frozen", False):
                raise ValueError("Install the packaged backend, not a development interpreter")
            daemon.install(Path(sys.executable), paths, confirmed=args.confirm_install, profile_file=args.profile_file, enable_model=args.enable_model)
            return 0
        return daemon.run(paths, RuntimeSettings(), profile, enable_model=args.enable_model)
    except (OSError, ValueError, PermissionError):
        print("Local service action failed; check private configuration and owned instance.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
