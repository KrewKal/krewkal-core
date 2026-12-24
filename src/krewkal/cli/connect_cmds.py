"""``krewkal connect``, ``disconnect``, ``uninstall``, the tool part of ``doctor``, and the
connect step of ``init`` (docs/contracts/cli.md section 2).

The CLI never writes tool settings itself (local-api.md section 3). It finds the tool
binaries on the person's PATH, passes their absolute paths to the daemon, and the daemon
runs the presence check and makes the edits. ``doctor`` reads the files directly, so it
works with the daemon down.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from krewkal.connectors import registry, state
from krewkal.connectors.common import ConnectorError, Env

if TYPE_CHECKING:
    from krewkal.cli.commands import Out
    from krewkal.core.paths import KrewkalHome

LEVEL_NOTE = {
    "guarded": "a blocking hook you or a repo setting can switch off",
    "advisory": "the hook is missing or switched off; calls are not checked",
    "not connected": "",
}
STOP_WAIT_S = 15.0


def find_bins(path_env: str | None = None) -> dict[str, str]:
    """Absolute paths of the tool binaries on PATH (not resolved, so names stay)."""
    search = path_env if path_env is not None else os.environ.get("PATH", "")
    found: dict[str, str] = {}
    for name in registry.BINARIES:
        hit = shutil.which(name, path=search)
        if hit:
            found[name] = os.path.abspath(hit)
    crew = Path.home() / ".kiro" / "crew-venv" / "bin" / "kirocrew"
    if "kirocrew" not in found and os.access(crew, os.X_OK):
        found["kirocrew"] = str(crew)
    return found


def local_env(home: KrewkalHome, workspace: Path | None = None) -> Env:
    """The connector environment as the CLI sees it (for detection and doctor)."""
    crew = os.environ.get("KIROCREW_HOME")
    return Env(
        user_home=Path.home(),
        kk_home=home.root,
        python=sys.executable,
        bins=find_bins(),
        workspace=workspace,
        kirocrew_home=Path(crew).absolute() if crew else None,
        mcp=registry.mcp_available(),
    )


def request_params(env: Env) -> dict[str, Any]:
    """What the daemon needs to know about this machine."""
    params: dict[str, Any] = {"bins": dict(env.bins)}
    if env.workspace is not None:
        params["workspace"] = str(env.workspace)
    if env.kirocrew_home is not None:
        params["kirocrew_home"] = str(env.kirocrew_home)
    return params


def add_parsers(sub: Any, common: argparse.ArgumentParser) -> None:
    """Register ``connect``, ``disconnect`` and ``uninstall``."""
    tools_help = "claude, kiro, kirocrew, cursor, codex (default: every tool found)"
    connect = sub.add_parser(
        "connect",
        parents=[common],
        help="add KrewKal's hooks to agent tools (needs presence)",
    )
    connect.add_argument("tools", nargs="*", help=tools_help)
    connect.add_argument("--scope", choices=("user", "project"), default="user")
    connect.add_argument("--dry-run", action="store_true", help="print the edits, change nothing")
    disconnect = sub.add_parser(
        "disconnect",
        parents=[common],
        help="remove KrewKal's hooks from agent tools (needs presence)",
    )
    disconnect.add_argument("tools", nargs="*", help="default: every connected tool")
    disconnect.add_argument("--dry-run", action="store_true")
    uninstall = sub.add_parser(
        "uninstall",
        parents=[common],
        help="disconnect every tool, stop the daemon, remove the service (needs presence)",
    )
    uninstall.add_argument(
        "--keep-data", action="store_true", help="keep $KREWKAL_HOME (store and recorder)"
    )
    uninstall.add_argument(
        "--purge",
        action="store_true",
        help="also delete the recorder chain instead of keeping a copy",
    )


def _resolve_tools(names: list[str], out: Out) -> list[str] | None:
    tools: list[str] = []
    for name in names:
        try:
            tool = registry.resolve(name)
        except ConnectorError as exc:
            out.error("invalid_params", str(exc))
            return None
        if tool not in tools:
            tools.append(tool)
    return tools


def describe_results(result: dict[str, Any], *, verb: str) -> str:
    """Human lines for a connect or disconnect result."""
    lines = []
    for item in result.get("results", []):
        tool = item["tool"]
        if not item.get("ok"):
            lines.append(f"{tool}: not {verb}: {item.get('error')}")
            continue
        level = item.get("level")
        head = f"{tool}: {verb}"
        if level:
            tested = "" if item.get("live_tested") else ", configuration only: not live-tested"
            head += f", level {level} ({LEVEL_NOTE.get(level, '')}{tested})"
        lines.append(head)
        for change in item.get("changes", []):
            detail = f" ({change['detail']})" if change.get("detail") else ""
            lines.append(f"  {change['action']:<7} {change['path']}{detail}")
        for check in item.get("checks", []):
            if check["status"] != "ok":
                lines.append(f"  {check['status']:<7} {check['check']}: {check['detail']}")
    if result.get("dry_run"):
        lines.append("Dry run: nothing was changed.")
    return "\n".join(lines) or "Nothing to do."


def connect_tools(  # noqa: PLR0913 - keyword-only options
    home: KrewkalHome,
    out: Out,
    tools: list[str],
    *,
    scope: str,
    dry_run: bool,
    workspace: Path | None,
) -> tuple[int, dict[str, Any]]:
    """Ask the daemon to connect ``tools``. Returns the exit code and the result.

    A dry run is planned here, from the same connector code the daemon runs, so it works
    before ``init`` and with the daemon down. It writes nothing and needs no presence.
    """
    from krewkal.cli.commands import EXIT_FAILED, EXIT_OK, call  # noqa: PLC0415
    from krewkal.connectors.handlers import plan_connect  # noqa: PLC0415

    env = local_env(home, workspace)
    if dry_run:
        result = plan_connect(env, tools, scope)
    else:
        params = {**request_params(env), "tools": tools, "scope": scope, "dry_run": False}
        if not (out.as_json or out.quiet):
            out.stderr.write("Waiting for your approval in the system prompt...\n")
        result = call(home, "connector.connect", params, presence=True)
    failed = any(not r.get("ok") for r in result.get("results", []))
    return (EXIT_FAILED if failed else EXIT_OK), result


def cmd_connect(args: argparse.Namespace, home: KrewkalHome, out: Out) -> int:
    """``krewkal connect [<tool>...] [--scope] [--dry-run]``."""
    tools = _resolve_tools(list(args.tools), out)
    if tools is None:
        return 2
    workspace = Path(os.path.realpath(os.getcwd()))
    if not tools:
        tools = registry.detected(local_env(home, workspace))
        if not tools:
            out.result({"results": []}, "No supported agent tool was found on this machine.")
            return 0
    code, result = connect_tools(
        home, out, tools, scope=args.scope, dry_run=args.dry_run, workspace=workspace
    )
    text = describe_results(result, verb="connected")
    if args.dry_run and any(r.get("ok") for r in result.get("results", [])):
        text += (
            f"\nconnect also records each tool in {state.state_path(home.root)} and keeps a "
            f"copy of every file it changes under {home.root / 'connectors' / 'backups'}."
        )
    out.result(result, text)
    return code


def cmd_disconnect(args: argparse.Namespace, home: KrewkalHome, out: Out) -> int:
    """``krewkal disconnect [<tool>...] [--dry-run]``."""
    from krewkal.cli.commands import EXIT_FAILED, EXIT_OK, call  # noqa: PLC0415

    tools = _resolve_tools(list(args.tools), out)
    if tools is None:
        return 2
    env = local_env(home, Path(os.path.realpath(os.getcwd())))
    params: dict[str, Any] = {**request_params(env), "dry_run": args.dry_run}
    if tools:
        params["tools"] = tools
    if not args.dry_run and not (out.as_json or out.quiet):
        out.stderr.write("Waiting for your approval in the system prompt...\n")
    result = call(home, "connector.disconnect", params, presence=not args.dry_run)
    out.result(result, describe_results(result, verb="disconnected"))
    return EXIT_FAILED if any(not r.get("ok") for r in result.get("results", [])) else EXIT_OK


def _pid_alive(home: KrewkalHome) -> bool:
    try:
        pid = int(home.pid_file.read_text().strip())
    except (OSError, ValueError):
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def cmd_uninstall(args: argparse.Namespace, home: KrewkalHome, out: Out) -> int:
    """``krewkal uninstall [--keep-data] [--purge]``.

    1. The daemon checks presence, disconnects every tool and stops.
    2. The CLI removes the user service (LaunchAgent or systemd unit).
    3. Unless ``--keep-data``: the recorder chain is copied to
       ``~/krewkal-record-<time>`` (skipped with ``--purge``) and ``$KREWKAL_HOME`` is
       deleted.
    """
    from krewkal.cli.commands import EXIT_FAILED, EXIT_OK, call  # noqa: PLC0415
    from krewkal.core.service_install import uninstall_service  # noqa: PLC0415

    env = local_env(home, Path(os.path.realpath(os.getcwd())))
    if not (out.as_json or out.quiet):
        out.stderr.write("Waiting for your approval in the system prompt...\n")
    result = call(
        home, "uninstall", {**request_params(env), "keep_data": args.keep_data}, presence=True
    )
    service = uninstall_service()
    deadline = time.monotonic() + STOP_WAIT_S
    while _pid_alive(home) and time.monotonic() < deadline:
        time.sleep(0.1)
    stopped = not _pid_alive(home)
    lines = [describe_results(result, verb="disconnected"), f"Service: {service}"]
    value: dict[str, Any] = {**result, "service": service, "daemon_stopped": stopped}
    if not args.keep_data:
        if not stopped:
            out.error("internal", "the daemon did not stop; KrewKal data was not deleted")
            return EXIT_FAILED
        if not args.purge and home.recorder_dir.is_dir():
            stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
            keep = Path.home() / f"krewkal-record-{stamp}"
            shutil.copytree(home.recorder_dir, keep)
            value["record_copy"] = str(keep)
            lines.append(f"Record:  the signed chain was copied to {keep}")
        shutil.rmtree(home.root, ignore_errors=True)
        value["home_removed"] = not home.root.exists()
        lines.append(f"Removed: {home.root}")
    lines.append(
        "Left in place: workspace .krewkal/ policy files, OS keychain items under the "
        "service dev.krewkal, and the krewkal package (uv tool uninstall krewkal)."
    )
    out.result(value, "\n".join(lines))
    failed = any(not r.get("ok") for r in result.get("results", []))
    return EXIT_FAILED if failed else EXIT_OK


def init_connect(
    home: KrewkalHome, out: Out, args: argparse.Namespace, workspace: Path
) -> tuple[int, dict[str, Any] | None, str]:
    """The connect step of ``init``: every detected tool (or ``--tools``) in one prompt."""
    if getattr(args, "no_connect", False):
        return 0, None, "Tools:     not connected (--no-connect); run 'krewkal connect' later"
    names = [t for t in (getattr(args, "tools", None) or "").split(",") if t.strip()]
    tools = _resolve_tools(names, out) if names else registry.detected(local_env(home, workspace))
    if tools is None:
        return 2, None, ""
    if not tools:
        return 0, None, "Tools:     none found; run 'krewkal connect <tool>' after installing one"
    code, result = connect_tools(home, out, tools, scope="user", dry_run=False, workspace=workspace)
    text = "Tools:\n" + "\n".join(
        "  " + line for line in describe_results(result, verb="connected").splitlines()
    )
    return code, result, text


def doctor_tools(home: KrewkalHome, workspace: Path) -> list[dict[str, Any]]:
    """Per-tool level and findings, read from the files. Works with the daemon down."""
    env = local_env(home, workspace)
    known = state.load(home.root)
    report = []
    for tool, connector in registry.CONNECTORS.items():
        entry = known.get(tool)
        if entry is None and not connector.detect(env):
            continue
        level, checks = connector.doctor(env, entry)
        report.append(
            {
                "tool": tool,
                "connected": entry is not None,
                "level": level,
                "live_tested": connector.live_tested,
                "checks": [c.to_json() for c in checks],
            }
        )
    return report


def describe_doctor_tools(report: list[dict[str, Any]]) -> str:
    """Human lines for the tool section of ``doctor``."""
    if not report:
        return "Tools: no supported agent tool found or connected."
    lines = ["Tools:"]
    for item in report:
        tested = "" if item["live_tested"] else " (configuration only, not live-tested)"
        lines.append(f"  {item['tool']}: {item['level']}{tested}")
        for check in item["checks"]:
            lines.append(f"    {check['status']:<5} {check['check']}: {check['detail']}")
    return "\n".join(lines)
