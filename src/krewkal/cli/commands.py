"""The ``krewkal`` subcommands built so far (docs/contracts/cli.md section 2).

Exit codes (section 1): 0 success, 1 failed, 2 usage, 3 daemon not reachable, 4 presence
check failed or unavailable, 5 refused by policy or run state, 6 verify passed with gaps.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TextIO

from krewkal import __version__
from krewkal.connectors.shim.killfiles import WORKSPACE_FILE
from krewkal.core import rpc
from krewkal.core.errors import UnsafeHomeError
from krewkal.core.paths import KrewkalHome, atomic_write, check_private
from krewkal.core.presence.macos_auth import is_dev_build
from krewkal.core.presence.service import MemorySink, PresenceService, platform_provider
from krewkal.core.presence.testmode import scripted_result

DESCRIPTION = (
    "Shared run memory, guardrails and a signed flight recorder for multi-agent coding workflows."
)
EPILOG = (
    "Built: run, approve, verify, doctor, hook. Planned (docs/contracts/cli.md): init, "
    "connect, disconnect, board, policy, deny, alerts, export, judge, box, console, "
    "recorder, uninstall, mcp. See docs/STATUS.md."
)

EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_UNREACHABLE, EXIT_PRESENCE, EXIT_REFUSED = 0, 1, 2, 3, 4, 5
PRESENCE_ERRORS = frozenset({"presence_required", "presence_failed"})
REFUSED_ERRORS = frozenset(
    {
        "run_not_active",
        "deadline_passed",
        "cap_exceeded",
        "policy_denied",
        "policy_guided",
        "approval_pending",
        "not_permitted",
        "policy_unapproved",
        "run_exists",
        "token_revoked",
    }
)
PRESENCE_TIMEOUT_S = 130.0
DEFAULT_TIMEOUT_S = 30.0


class Out:
    """Writes human or JSON output."""

    def __init__(self, as_json: bool, quiet: bool, stdout: TextIO, stderr: TextIO) -> None:
        self.as_json = as_json
        self.quiet = quiet
        self.stdout = stdout
        self.stderr = stderr

    def result(self, value: Any, text: str) -> None:
        """Print a successful result."""
        if self.as_json:
            self.stdout.write(json.dumps(value, ensure_ascii=True, sort_keys=True) + "\n")
        elif not self.quiet:
            self.stdout.write(text.rstrip("\n") + "\n")

    def error(self, code: str, message: str) -> None:
        """Print an error in the chosen format."""
        if self.as_json:
            body = {"error": {"code": code, "message": message}}
            self.stdout.write(json.dumps(body, ensure_ascii=True) + "\n")
        else:
            self.stderr.write(f"krewkal: {message}\n")


def exit_for(name: str) -> int:
    """Exit code for a local API error name."""
    if name in PRESENCE_ERRORS:
        return EXIT_PRESENCE
    if name in REFUSED_ERRORS:
        return EXIT_REFUSED
    return EXIT_FAILED


def _common() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--home", default=argparse.SUPPRESS, help="KrewKal home directory")
    common.add_argument(
        "--json", action="store_true", default=argparse.SUPPRESS, help="machine output"
    )
    common.add_argument(
        "--quiet", action="store_true", default=argparse.SUPPRESS, help="less output"
    )
    return common


def build_parser() -> argparse.ArgumentParser:
    """The full parser."""
    common = _common()
    parser = argparse.ArgumentParser(
        prog="krewkal", description=DESCRIPTION, epilog=EPILOG, parents=[common]
    )
    parser.add_argument("--version", action="version", version=f"krewkal {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    run = sub.add_parser("run", help="start, inspect, pause, resume, kill or end a run")
    run_sub = run.add_subparsers(dest="run_command", metavar="<run command>", required=True)
    start = run_sub.add_parser(
        "start", parents=[common], help="start a run on a task file (needs presence)"
    )
    start.add_argument("taskfile")
    for name, text in (
        ("status", "show a run"),
        ("pause", "pause a run"),
        ("resume", "resume a paused run (needs presence)"),
        ("end", "end a run normally"),
    ):
        cmd = run_sub.add_parser(name, parents=[common], help=text)
        cmd.add_argument("run_id", nargs="?")
        if name == "pause":
            cmd.add_argument("--reason")
    kill = run_sub.add_parser(
        "kill", parents=[common], help="kill a run; works with the daemon down"
    )
    kill.add_argument("run_id", nargs="?")
    kill.add_argument("--all", action="store_true", help="write the global kill file")
    kill.add_argument("--reason")

    approve = sub.add_parser(
        "approve", parents=[common], help="grant a Confirm approval (needs presence)"
    )
    approve.add_argument("approval_id")

    verify = sub.add_parser("verify", parents=[common], help="verify the flight recorder")
    target = verify.add_mutually_exclusive_group()
    target.add_argument("--local", action="store_true", help="verify the local chain")
    target.add_argument("bundle", nargs="?", help="an incident bundle to verify offline")
    verify.add_argument("--pin")
    verify.add_argument("--anchors", action="store_true")

    doctor = sub.add_parser("doctor", parents=[common], help="check this install")
    doctor.add_argument("--fix", action="store_true", help="repair hooks (needs presence)")

    sub.add_parser(
        "hook",
        help="the hook shim, called by agent tools: krewkal hook <tool> <event> --home --path",
    )
    return parser


def _client() -> dict[str, str]:
    return {"kind": "cli", "version": __version__}


def call(home: KrewkalHome, method: str, params: dict[str, Any], *, presence: bool = False) -> Any:
    """Call a method on the admin socket."""
    return rpc.call(
        str(home.admin_socket),
        method,
        {**params, "client": _client()},
        connect_timeout=1.0,
        total_timeout=PRESENCE_TIMEOUT_S if presence else DEFAULT_TIMEOUT_S,
    )


def describe_run(run: dict[str, Any]) -> str:
    """Human summary of a run object."""
    caps = run.get("caps", {})
    counters = run.get("counters", {})
    return "\n".join(
        [
            f"Run:       {run['run_id']}",
            f"State:     {run['state']} ({run['state_reason']})",
            f"Task:      {run['task']['title']} ({run['task']['sha256'][:15]}...)",
            f"Workspace: {run['workspace']['root']}",
            f"Deadline:  {run['deadline']['duration']} (until {run['deadline']['at']}), "
            "cannot be extended",
            f"Caps:      {caps.get('max_agents')} agents, "
            f"{caps.get('max_posts_per_agent')} posts per agent, "
            f"{caps.get('max_tool_calls_per_agent')} tool calls per agent",
            f"Counters:  {counters.get('tool_calls', 0)} tool calls, "
            f"{counters.get('posts', 0)} posts",
        ]
    )


def _target(args: argparse.Namespace) -> dict[str, str]:
    if getattr(args, "run_id", None):
        return {"run_id": args.run_id}
    return {"workspace": os.path.realpath(os.getcwd())}


def cmd_run(args: argparse.Namespace, home: KrewkalHome, out: Out) -> int:
    """``krewkal run ...``."""
    sub = args.run_command
    if sub == "kill":
        return cmd_kill(args, home, out)
    if sub == "start":
        workspace = os.path.realpath(os.getcwd())
        if not (out.as_json or out.quiet):
            out.stderr.write("Waiting for your approval in the system prompt...\n")
        run = call(
            home, "run.start", {"workspace": workspace, "task_path": args.taskfile}, presence=True
        )
        out.result(run, describe_run(run) + f"\nStarted {run['run_id']}.")
        return EXIT_OK
    if sub == "status":
        run = call(home, "run.status", _target(args))
        out.result(run, describe_run(run))
        return EXIT_OK
    method = {"pause": "run.pause", "resume": "run.resume", "end": "run.end"}[sub]
    params = _target(args)
    if "run_id" not in params:
        params = {"run_id": call(home, "run.status", params)["run_id"]}
    if sub == "pause" and args.reason:
        params["reason"] = args.reason
    run = call(home, method, params, presence=sub == "resume")
    verb = {"pause": "Paused", "resume": "Resumed", "end": "Ended"}[sub]
    out.result(run, f"{verb} {run['run_id']} ({run['state_reason']}).")
    return EXIT_OK


def _offline_runs_for(home: KrewkalHome, cwd: str) -> list[str]:
    found: list[str] = []
    if not home.runs_dir.is_dir():
        return found
    for entry in sorted(home.runs_dir.iterdir()):
        try:
            root = (entry / WORKSPACE_FILE).read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if cwd == root or cwd.startswith(root.rstrip("/") + "/"):
            found.append(entry.name)
    return found


def cmd_kill(args: argparse.Namespace, home: KrewkalHome, out: Out) -> int:
    """``krewkal run kill``: the kill file first, then the daemon."""
    note = f"person_kill {args.reason or ''}".strip() + "\n"
    if args.all:
        home.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write(home.kill_file, note)
        out.result(
            {"kill_file": str(home.kill_file)}, f"Global kill file written: {home.kill_file}"
        )
        return EXIT_OK
    params = _target(args)
    try:
        if "run_id" not in params:
            params = {"run_id": call(home, "run.status", params)["run_id"]}
        run = call(home, "run.kill", params)
    except rpc.DaemonUnreachableError:
        cwd = os.path.realpath(os.getcwd())
        run_ids = [args.run_id] if args.run_id else _offline_runs_for(home, cwd)
        paths = []
        for run_id in run_ids:
            path = home.run_kill_file(run_id)
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            atomic_write(path, note)
            paths.append(str(path))
        if not paths:
            path = Path(cwd) / ".krewkal" / "KILL"
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            atomic_write(path, note)
            paths.append(str(path))
        out.result(
            {"kill_files": paths, "daemon": "unreachable"},
            "The daemon was not reachable. Kill file written: "
            + ", ".join(paths)
            + ". Hooks deny every call while it exists.",
        )
        return EXIT_OK
    out.result(run, f"Killed {run['run_id']} ({run['state_reason']}). Kill file written.")
    return EXIT_OK


def cmd_approve(args: argparse.Namespace, home: KrewkalHome, out: Out) -> int:
    """``krewkal approve <approval_id>``."""
    result = call(home, "approval.grant", {"approval_id": args.approval_id}, presence=True)
    out.result(result, f"Approved {result['approval_id']} at {result['granted_at']}.")
    return EXIT_OK


def cmd_verify(args: argparse.Namespace, home: KrewkalHome, out: Out) -> int:
    """``krewkal verify``: the local chain through the daemon; bundles offline."""
    if args.bundle:
        out.error("not_built", "Offline bundle verification is not built yet.")
        return EXIT_FAILED
    try:
        report = call(home, "recorder.verify", {"anchors": bool(args.anchors)})
    except rpc.RpcError as exc:
        if exc.name == "method_not_found":
            out.error("not_built", "The recorder is not part of this daemon build yet.")
            return EXIT_FAILED
        raise
    ok = isinstance(report, dict) and report.get("ok") is True
    out.result(report, "Verified." if ok else "Verification failed.")
    if ok and report.get("gaps"):
        return 6
    return EXIT_OK if ok else EXIT_FAILED


def _shim_sha256() -> str:
    """SHA-256 over the shim's source files, so changes to them are visible (X4)."""
    root = Path(__file__).resolve().parent.parent / "connectors" / "shim"
    digest = hashlib.sha256()
    for path in sorted(root.glob("*.py")):
        digest.update(path.name.encode() + b"\0" + path.read_bytes())
    return "sha256:" + digest.hexdigest()


def doctor_checks(home: KrewkalHome) -> list[dict[str, str]]:
    """The first doctor slice. Works with the daemon down."""
    checks: list[dict[str, str]] = []

    def add(name: str, status: str, detail: str) -> None:
        checks.append({"check": name, "status": status, "detail": detail})

    try:
        check_private(home.root)
        add("home", "ok", f"{home.root} is private to this user")
    except UnsafeHomeError as exc:
        add("home", "fail", str(exc))
    for label, path in (
        ("decision socket", home.decision_socket),
        ("admin socket", home.admin_socket),
    ):
        try:
            rpc.call(str(path), "daemon.health", {"client": _client()}, total_timeout=2.0)
            add(label, "ok", "daemon answered")
        except (rpc.DaemonUnreachableError, rpc.RpcError) as exc:
            add(label, "fail", f"daemon not reachable: {exc}")
    if scripted_result(home.root) is not None:
        add("presence", "warn", "test mode is active for this temporary home")
    else:
        provider = platform_provider(home.root)
        service = PresenceService(home=home.root, records=MemorySink(), provider=provider)
        status = service.status()
        state = "ok" if status["available"] else "fail"
        add("presence", state, f"{status['method']}: {status['detail']}")
        if status["method"] == "macos_local_auth" and is_dev_build():
            add("presence helper", "warn", "development build: unsigned helper accepted")
        if status["method"] == "linux_sudo":
            add("presence", "warn", "sudo fallback is weaker than polkit")
    add("hook shim", "ok", f"source {_shim_sha256()[:23]}...; hooks must run it with python -I")
    return checks


def cmd_doctor(args: argparse.Namespace, home: KrewkalHome, out: Out) -> int:
    """``krewkal doctor [--fix]``."""
    if args.fix:
        result = call(home, "doctor.fix", {}, presence=True)
        out.result(result, f"Repaired: {', '.join(result.get('repaired', [])) or 'nothing'}.")
        return EXIT_OK
    checks = doctor_checks(home)
    text = "\n".join(f"{c['status']:<5} {c['check']}: {c['detail']}" for c in checks)
    out.result({"checks": checks}, text)
    return EXIT_FAILED if any(c["status"] == "fail" for c in checks) else EXIT_OK


def run_cli(argv: Sequence[str], stdout: TextIO | None = None, stderr: TextIO | None = None) -> int:
    """Parse and run one command."""
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    parser = build_parser()
    try:
        args = parser.parse_args(list(argv))
    except SystemExit as exc:
        if exc.code in (0, None):
            raise
        return EXIT_USAGE
    if args.command is None:
        parser.print_help(stdout)
        return EXIT_OK
    out = Out(getattr(args, "json", False), getattr(args, "quiet", False), stdout, stderr)
    home = KrewkalHome.resolve(getattr(args, "home", None))
    handlers = {"run": cmd_run, "approve": cmd_approve, "verify": cmd_verify, "doctor": cmd_doctor}
    try:
        return handlers[args.command](args, home, out)
    except rpc.DaemonUnreachableError as exc:
        out.error("daemon_unreachable", f"The KrewKal daemon is not reachable ({exc}).")
        return EXIT_UNREACHABLE
    except rpc.RpcError as exc:
        out.error(exc.name, exc.message)
        return exit_for(exc.name)
