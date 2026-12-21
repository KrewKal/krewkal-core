"""The ``krewkal`` subcommands built so far (docs/contracts/cli.md section 2).

Exit codes (section 1): 0 success, 1 failed, 2 usage, 3 daemon not reachable, 4 presence
check failed or unavailable, 5 refused by policy or run state, 6 verify passed with gaps.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TextIO

from krewkal import __version__
from krewkal.cli.connect_cmds import add_parsers as add_connect_parsers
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
    "Built: init, connect, disconnect, uninstall, run, policy, approve, deny, verify, "
    "doctor, hook. Planned (docs/contracts/cli.md): board, alerts, export, judge, box, "
    "console, recorder, mcp. See docs/STATUS.md."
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
DAEMON_START_TIMEOUT_S = 20.0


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

    init = sub.add_parser(
        "init",
        parents=[common],
        help="set up KrewKal: home, daemon, recorder chain, starter policy (needs presence)",
    )
    init.add_argument("workspace", nargs="?", help="workspace for the starter policy (default .)")
    init.add_argument(
        "--no-service",
        action="store_true",
        help="start the daemon as a background process instead of a launchd/systemd service",
    )
    init.add_argument(
        "--insecure-file-keys",
        action="store_true",
        help="with --no-service: keep keys in 0600 files when no OS keychain exists (weaker)",
    )
    init.add_argument(
        "--no-connect", action="store_true", help="do not add hooks to the agent tools found"
    )
    init.add_argument(
        "--tools", help="comma-separated tools to connect instead of every tool found"
    )
    add_connect_parsers(sub, common)

    policy = sub.add_parser("policy", help="show, check or apply the workspace policy")
    policy_sub = policy.add_subparsers(dest="policy_command", metavar="<policy command>")
    policy_sub.required = True
    policy_sub.add_parser("status", parents=[common], help="the approved policy for this workspace")
    policy_sub.add_parser(
        "apply", parents=[common], help="apply .krewkal/policy.yml (needs presence)"
    )
    check = policy_sub.add_parser("check", parents=[common], help="validate a policy file offline")
    check.add_argument("file", nargs="?", help="policy file (default .krewkal/policy.yml)")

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
    deny = sub.add_parser("deny", parents=[common], help="refuse a Confirm approval")
    deny.add_argument("approval_id")

    verify = sub.add_parser("verify", parents=[common], help="verify the flight recorder")
    target = verify.add_mutually_exclusive_group()
    target.add_argument("--local", action="store_true", help="verify the local chain")
    target.add_argument("bundle", nargs="?", help="an incident bundle to verify offline")
    verify.add_argument(
        "--pin",
        action="append",
        default=[],
        metavar="KEY_ID",
        help="key id obtained out of band that must be on the key path",
    )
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


def cmd_deny(args: argparse.Namespace, home: KrewkalHome, out: Out) -> int:
    """``krewkal deny <approval_id>``: refusing never needs presence."""
    result = call(home, "approval.deny", {"approval_id": args.approval_id})
    out.result(result, f"Denied {result['approval_id']}.")
    return EXIT_OK


def _workspace_arg(value: str | None) -> Path:
    return Path(os.path.realpath(value or os.getcwd()))


def cmd_policy(args: argparse.Namespace, home: KrewkalHome, out: Out) -> int:
    """``krewkal policy status|apply|check``."""
    from krewkal.policy.policy_file import (  # noqa: PLC0415
        POLICY_REL_PATH,
        PolicyError,
        parse_policy,
        rule_summary,
    )
    from krewkal.policy.rules import unevaluated_kinds  # noqa: PLC0415

    workspace = _workspace_arg(None)
    sub = args.policy_command
    if sub == "check":
        path = Path(args.file) if args.file else workspace / POLICY_REL_PATH
        try:
            loaded = parse_policy(path.read_bytes())
        except OSError as exc:
            out.error("invalid_params", f"cannot read {path}: {type(exc).__name__}")
            return EXIT_FAILED
        except PolicyError as exc:
            out.error("invalid_params", "policy is not valid: " + "; ".join(exc.problems))
            return EXIT_FAILED
        value = {
            "valid": True,
            "policy_version": loaded.version,
            "sha256": loaded.sha256,
            "rules": rule_summary(loaded.doc),
            "unevaluated_kinds": unevaluated_kinds(loaded.doc),
        }
        out.result(value, f"Valid: version {loaded.version}, {value['rules']} rules.")
        return EXIT_OK
    if sub == "status":
        status = call(home, "policy.status", {"workspace": str(workspace)})
        if not status.get("approved"):
            out.result(status, f"No applied policy for {workspace}.")
            return EXIT_OK
        text = (
            f"Policy version {status['policy_version']} ({status['sha256'][:19]}...), "
            f"{status['rules']} rules, applied {status['applied_at']}."
        )
        if not status["file_matches_approved"]:
            text += " The file on disk differs from the applied copy."
        out.result(status, text)
        return EXIT_OK
    if not (out.as_json or out.quiet):
        out.stderr.write("Waiting for your approval in the system prompt...\n")
    result = call(home, "policy.apply", {"workspace": str(workspace)}, presence=True)
    text = f"Applied policy version {result['policy_version']} ({result['rules']} rules)."
    if result.get("unevaluated_kinds"):
        text += " Not evaluated yet in this build: " + ", ".join(result["unevaluated_kinds"])
    out.result(result, text)
    return EXIT_OK


def daemon_reachable(home: KrewkalHome) -> bool:
    """True when the daemon answers ``daemon.health`` on the admin socket."""
    try:
        rpc.call(str(home.admin_socket), "daemon.health", {"client": _client()}, total_timeout=2.0)
    except (rpc.DaemonUnreachableError, rpc.RpcError):
        return False
    return True


def spawn_daemon(home: KrewkalHome, *, insecure_file_keys: bool) -> subprocess.Popen[bytes]:
    """Start ``krewkald`` for ``home`` as a detached background process."""
    argv = [sys.executable, "-m", "krewkal.core.daemon", "--home", str(home.root)]
    if insecure_file_keys:
        argv.append("--insecure-file-keys")
    home.logs_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    log_fd = os.open(home.logs_dir / "krewkald.log", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        return subprocess.Popen(  # noqa: S603  (fixed argv: this interpreter and module)
            argv,
            stdin=subprocess.DEVNULL,
            stdout=log_fd,
            stderr=log_fd,
            start_new_session=True,
            close_fds=True,
        )
    finally:
        os.close(log_fd)


def wait_for_daemon(
    home: KrewkalHome, proc: subprocess.Popen[bytes] | None, timeout: float
) -> bool:
    """Poll until the daemon answers, the process exits, or ``timeout`` passes."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if daemon_reachable(home):
            return True
        if proc is not None and proc.poll() is not None:
            return False
        time.sleep(0.1)
    return False


def _log_tail(home: KrewkalHome, lines: int = 5) -> str:
    try:
        text = (home.logs_dir / "krewkald.log").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return " | ".join(text.strip().splitlines()[-lines:])


def cmd_init(args: argparse.Namespace, home: KrewkalHome, out: Out) -> int:
    """``krewkal init [<workspace>]`` (cli.md section 2).

    Creates the home, starts the daemon (which creates the recorder chain and signing key
    on its first start), writes a starter ``.krewkal/policy.yml`` if there is none, and
    applies it through the daemon, which runs the presence check.
    """
    from krewkal.core.service_install import install_service  # noqa: PLC0415
    from krewkal.policy.policy_file import POLICY_REL_PATH, STARTER_POLICY  # noqa: PLC0415

    workspace = _workspace_arg(args.workspace)
    if not workspace.is_dir():
        out.error("invalid_params", f"{workspace} is not a directory")
        return EXIT_USAGE
    home.ensure()
    check_private(home.root)
    started = "already running"
    if not daemon_reachable(home):
        proc = None
        service = "not requested"
        if not args.no_service:
            service = install_service(home)
        if service in ("launchd", "systemd"):
            started = service
        else:
            proc = spawn_daemon(home, insecure_file_keys=args.insecure_file_keys)
            started = f"background process {proc.pid}"
        if not wait_for_daemon(home, proc, DAEMON_START_TIMEOUT_S):
            tail = _log_tail(home)
            out.error(
                "daemon_unreachable",
                "The daemon did not start." + (f" Log: {tail}" if tail else ""),
            )
            return EXIT_UNREACHABLE
    policy_path = workspace / POLICY_REL_PATH
    wrote = not policy_path.exists()
    if wrote:
        policy_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write(policy_path, STARTER_POLICY, mode=0o644)
    status = call(home, "policy.status", {"workspace": str(workspace)})
    if status.get("approved") and status.get("file_matches_approved"):
        applied: dict[str, Any] = status
    else:
        if not (out.as_json or out.quiet):
            out.stderr.write("Waiting for your approval in the system prompt...\n")
        applied = call(home, "policy.apply", {"workspace": str(workspace)}, presence=True)
    from krewkal.cli.connect_cmds import init_connect  # noqa: PLC0415

    connect_code, connected, tools_text = init_connect(home, out, args, workspace)
    value = {
        "home": str(home.root),
        "connected": connected,
        "daemon": started,
        "workspace": str(workspace),
        "policy_written": wrote,
        "policy_version": applied["policy_version"],
        "policy_sha256": applied["sha256"],
    }
    text = "\n".join(
        [
            f"Home:      {home.root}",
            f"Daemon:    {started}",
            f"Policy:    {policy_path} version {applied['policy_version']} "
            + ("(starter, written now)" if wrote else "(existing)"),
            "Recorder:  chain and signing key ready; check with 'krewkal verify'",
            *([tools_text] if tools_text else []),
            "Next:      'krewkal run start <taskfile>' in this workspace.",
        ]
    )
    out.result(value, text)
    return connect_code


def cmd_verify(args: argparse.Namespace, home: KrewkalHome, out: Out) -> int:
    """``krewkal verify``: offline, from files only (recorder.md section 7).

    It does not need the daemon, so it still works when the daemon is broken or stopped.
    """
    from krewkal.recorder.cli import run_verify  # noqa: PLC0415  (keeps the hook path fast)

    namespace = argparse.Namespace(
        home=home.root,
        bundle=Path(args.bundle) if args.bundle else None,
        local=bool(args.local),
        pin=list(args.pin or []),
        anchors=bool(args.anchors),
        json=out.as_json,
    )
    return run_verify(namespace)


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
    for label, path, kind in (
        ("decision socket", home.decision_socket, "shim"),
        ("admin socket", home.admin_socket, "cli"),
    ):
        # Each socket serves only its own client kinds (threat model X5), so probe the
        # decision socket the way the hook shim does.
        client = {"kind": kind, "version": __version__}
        try:
            rpc.call(str(path), "daemon.health", {"client": client}, total_timeout=2.0)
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
    from krewkal.cli import connect_cmds  # noqa: PLC0415

    workspace = Path(os.path.realpath(os.getcwd()))
    if args.fix:
        env = connect_cmds.local_env(home, workspace)
        if not (out.as_json or out.quiet):
            out.stderr.write("Waiting for your approval in the system prompt...\n")
        result = call(home, "doctor.fix", connect_cmds.request_params(env), presence=True)
        text = f"Repaired: {', '.join(result.get('repaired', [])) or 'nothing'}."
        for err in result.get("errors", []):
            text += f"\nNot repaired: {err['tool']}: {err['error']}"
        out.result(result, text)
        return EXIT_FAILED if result.get("errors") else EXIT_OK
    checks = doctor_checks(home)
    tools = connect_cmds.doctor_tools(home, workspace)
    text = "\n".join(f"{c['status']:<5} {c['check']}: {c['detail']}" for c in checks)
    text += "\n" + connect_cmds.describe_doctor_tools(tools)
    out.result({"checks": checks, "tools": tools}, text)
    failed = any(c["status"] == "fail" for c in checks) or any(
        c["status"] == "fail" for t in tools for c in t["checks"]
    )
    return EXIT_FAILED if failed else EXIT_OK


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
    from krewkal.cli import connect_cmds  # noqa: PLC0415

    handlers = {
        "init": cmd_init,
        "connect": connect_cmds.cmd_connect,
        "disconnect": connect_cmds.cmd_disconnect,
        "uninstall": connect_cmds.cmd_uninstall,
        "policy": cmd_policy,
        "run": cmd_run,
        "approve": cmd_approve,
        "deny": cmd_deny,
        "verify": cmd_verify,
        "doctor": cmd_doctor,
    }
    try:
        return handlers[args.command](args, home, out)
    except rpc.DaemonUnreachableError as exc:
        out.error("daemon_unreachable", f"The KrewKal daemon is not reachable ({exc}).")
        return EXIT_UNREACHABLE
    except rpc.RpcError as exc:
        out.error(exc.name, exc.message)
        return exit_for(exc.name)
