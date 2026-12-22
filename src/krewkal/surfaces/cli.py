"""``krewkal statusline`` and ``krewkal notify`` (docs/contracts/cli.md, surfaces.md).

``krewkal statusline`` with no subcommand is the status line itself and never reaches this
module: ``krewkal.cli.main`` sends it to :mod:`krewkal.surfaces.statusline` before the
full CLI is imported. Only ``--help``, ``install`` and ``remove`` are parsed here.
"""

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING, Any

from krewkal.core.paths import KrewkalHome

if TYPE_CHECKING:
    from krewkal.cli.commands import Out

EXIT_OK, EXIT_FAILED, EXIT_USAGE = 0, 1, 2
SUBCOMMANDS = ("install", "remove")


def add_parsers(sub: Any, common: argparse.ArgumentParser) -> None:
    """Add ``statusline`` and ``notify`` to the main parser."""
    line = sub.add_parser(
        "statusline",
        parents=[common],
        help="one line for Claude Code's status line; 'install' adds it (needs presence)",
    )
    line.add_argument(
        "action",
        nargs="?",
        choices=["show", *SUBCOMMANDS],
        default="show",
        help="show (default, what Claude Code runs), install or remove",
    )
    line.add_argument(
        "--print",
        dest="print_only",
        action="store_true",
        help="print the settings snippet instead of writing it",
    )

    notify = sub.add_parser(
        "notify",
        help="desktop notifications when a run needs you (off by default)",
    )
    notify_sub = notify.add_subparsers(dest="notify_command", metavar="<notify command>")
    notify_sub.required = True
    notify_sub.add_parser("status", parents=[common], help="current settings")
    for name, text in (
        ("on", "turn notifications on (needs presence)"),
        ("off", "turn notifications off (needs presence)"),
        ("set", "change the other settings (needs presence)"),
    ):
        item = notify_sub.add_parser(name, parents=[common], help=text)
        item.add_argument(
            "--lessons",
            choices=["on", "off"],
            help="also notify when agents propose lessons (at most once an hour)",
        )
        item.add_argument(
            "--quiet-hours",
            metavar="HH:MM-HH:MM|none",
            help="local hours when only paused or stopped runs notify",
        )
        item.add_argument(
            "--run-summary",
            choices=["on", "off"],
            help="print the end-of-run summary after run end and run kill",
        )
    notify_sub.add_parser("test", parents=[common], help="show one test notification")


def _call(home: KrewkalHome, method: str, params: dict[str, Any], *, presence: bool = False) -> Any:
    from krewkal.cli.commands import call  # noqa: PLC0415

    return call(home, method, params, presence=presence)


def _wait(out: Out) -> None:
    if not (out.as_json or out.quiet):
        out.stderr.write("Waiting for your approval in the system prompt...\n")


def cmd_statusline(args: argparse.Namespace, home: KrewkalHome, out: Out) -> int:
    """``krewkal statusline install|remove [--print]``."""
    if args.action == "show":
        # Reached only through run_cli (tests); the fast path normally handles it.
        from krewkal.surfaces.statusline import main  # noqa: PLC0415

        return main(["--home", str(home.root)], stdout=out.stdout)
    dry_run = bool(args.print_only)
    if not dry_run:
        _wait(out)
    result = _call(
        home,
        "surfaces.statusline",
        {"action": args.action, "dry_run": dry_run},
        presence=not dry_run,
    )
    status = result["status"]
    path = result["path"]
    if status == "other_statusline":
        text = (
            f"Claude Code already has a statusLine in {path}; KrewKal leaves it alone.\n"
            "To show KrewKal's line too, have your script also run this command and print "
            "its output:\n" + _command(result)
        )
        out.result(result, text)
        return EXIT_OK if args.action == "install" and dry_run else EXIT_FAILED
    texts = {
        "would_install": f"Add this to {path}:\n{result['snippet']}",
        "installed": f"KrewKal's status line is in {path}. Claude Code shows it from the "
        "next message.",
        "would_remove": f"Would remove KrewKal's statusLine from {path}.",
        "not_set": f"No KrewKal status line in {path}.",
    }
    out.result(result, texts.get(status, status))
    return EXIT_OK


def _command(result: dict[str, Any]) -> str:
    import json  # noqa: PLC0415

    try:
        return str(json.loads(result["snippet"])["statusLine"]["command"])
    except (KeyError, ValueError, TypeError):
        return "krewkal statusline"


def _describe(settings: dict[str, Any]) -> str:
    lines = [
        f"Notifications:    {'on' if settings.get('notify') else 'off'}",
        f"Lesson notices:   {'on' if settings.get('notify_lessons') else 'off'}",
        f"Quiet hours:      {settings.get('quiet_hours') or 'none'}",
        f"Run summary:      {'on' if settings.get('run_summary', True) else 'off'}",
    ]
    if "notifier" in settings:
        lines.append(f"Shown with:       {settings.get('notifier') or 'nothing found'}")
    if "statusline" in settings:
        lines.append(f"Status line:      {settings['statusline']}")
    if settings.get("config_hand_edited"):
        lines.append("config.toml was changed outside KrewKal: these are the defaults.")
    return "\n".join(lines)


def _params(args: argparse.Namespace) -> dict[str, Any] | None:
    params: dict[str, Any] = {}
    if args.notify_command in ("on", "off"):
        params["notify"] = args.notify_command == "on"
    if args.lessons is not None:
        params["notify_lessons"] = args.lessons == "on"
    if args.run_summary is not None:
        params["run_summary"] = args.run_summary == "on"
    if args.quiet_hours is not None:
        params["quiet_hours"] = None if args.quiet_hours == "none" else args.quiet_hours
    return params or None


def cmd_notify(args: argparse.Namespace, home: KrewkalHome, out: Out) -> int:
    """``krewkal notify status|on|off|set|test``."""
    sub = args.notify_command
    if sub == "status":
        settings = _call(home, "surfaces.status", {})
        out.result(settings, _describe(settings))
        return EXIT_OK
    if sub == "test":
        result = _call(home, "surfaces.notify_test", {})
        text = "Test notification sent." if result["shown"] else f"Not shown: {result['reason']}."
        out.result(result, text)
        return EXIT_OK if result["shown"] else EXIT_FAILED
    params = _params(args)
    if params is None:
        out.error("invalid_params", "nothing to change; see krewkal notify set --help")
        return EXIT_USAGE
    _wait(out)
    settings = _call(home, "surfaces.configure", params, presence=True)
    out.result(settings, _describe(settings))
    return EXIT_OK


def run_summary_enabled(home: KrewkalHome) -> bool:
    """``[surfaces] run_summary`` from config.toml; on when unset or unreadable."""
    from krewkal.core.config import parse_config  # noqa: PLC0415
    from krewkal.core.errors import ConfigError  # noqa: PLC0415
    from krewkal.surfaces.notify import Settings  # noqa: PLC0415

    try:
        data = parse_config(home.config.read_bytes())
    except (OSError, ConfigError):
        return True
    return Settings.from_config(data).run_summary


def summary_text(home: KrewkalHome, run: dict[str, Any]) -> str:
    """The rendered summary a ``run.end`` or ``run.kill`` answer carries, or ``""``."""
    from krewkal.surfaces.summary import render_summary  # noqa: PLC0415

    doc = run.get("summary")
    if not isinstance(doc, dict) or not run_summary_enabled(home):
        return ""
    try:
        return render_summary(doc)
    except (KeyError, TypeError, ValueError):
        return ""
