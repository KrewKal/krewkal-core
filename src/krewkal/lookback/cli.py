"""``krewkal lookback`` (docs/contracts/lookback.md, cli.md).

Works with no daemon, no run and no policy: it only reads transcripts and prints.
"""

from __future__ import annotations

import argparse
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from krewkal.core.paths import KrewkalHome

if TYPE_CHECKING:
    from krewkal.cli.commands import Out

EXIT_OK, EXIT_FAILED, EXIT_USAGE = 0, 1, 2
MAX_DAYS = 90
DEFAULT_DAYS = 14


def add_parsers(sub: Any, common: argparse.ArgumentParser) -> None:
    """Add ``lookback`` to the main parser."""
    parser = sub.add_parser(
        "lookback",
        parents=[common],
        help="read-only: what your agents did in the last days, and what KrewKal would do",
    )
    parser.add_argument(
        "--days", type=int, default=DEFAULT_DAYS, help=f"days back, 1 to {MAX_DAYS} (default 14)"
    )
    parser.add_argument("--project", help="only calls made in this directory or below it")
    parser.add_argument(
        "--md", action="store_true", help="Markdown output, for a pull request or a channel"
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="run on bundled sample transcripts (labelled DEMO DATA), not your own",
    )
    parser.add_argument(
        "--claude-dir",
        help=argparse.SUPPRESS,  # tests and odd layouts: default ~/.claude/projects
    )
    parser.add_argument("--kiro-dir", help=argparse.SUPPRESS)  # default ~/.kiro/sessions/cli


def _now() -> datetime:
    return datetime.now(UTC)


def cmd_lookback(args: argparse.Namespace, home: KrewkalHome, out: Out) -> int:
    """``krewkal lookback [--days N] [--project PATH] [--json|--md]``."""
    from krewkal.lookback.analyze import Lookback  # noqa: PLC0415
    from krewkal.lookback.report import build_doc  # noqa: PLC0415
    from krewkal.lookback.sources import scan  # noqa: PLC0415

    if not 1 <= args.days <= MAX_DAYS:
        out.error("invalid_params", f"--days takes 1 to {MAX_DAYS}")
        return EXIT_USAGE
    if args.demo:
        if args.project:
            out.error("invalid_params", "--demo reads only the sample transcripts; drop --project")
            return EXIT_USAGE
        return _demo(args, home, out)
    project = None
    if args.project:
        project = os.path.realpath(os.path.expanduser(args.project))
        if not os.path.isdir(project):
            out.error("invalid_params", f"{args.project} is not a directory")
            return EXIT_USAGE
    user_home = os.path.expanduser("~")
    claude_root = Path(args.claude_dir or os.path.join(user_home, ".claude", "projects"))
    kiro_root = Path(args.kiro_dir or os.path.join(user_home, ".kiro", "sessions", "cli"))
    now = _now()
    since = now - timedelta(days=args.days)
    lookback = Lookback(krewkal_home=str(home.root), user_home=user_home, project=project, now=now)
    stats = scan(lookback.add, since=since, claude_root=claude_root, kiro_root=kiro_root)
    sources = [
        name
        for name, root in (("claude_code", claude_root), ("kiro_cli", kiro_root))
        if root.is_dir()
    ]
    doc = build_doc(lookback, stats, since=since, until=now, days=args.days, sources=sources)
    _print(args, out, doc)
    return EXIT_OK


def _demo(args: argparse.Namespace, home: KrewkalHome, out: Out) -> int:
    """``--demo``: the bundled sample transcripts, every section labelled DEMO DATA.

    Nothing under the user's home is read: the transcripts come from the package and
    the analyzer's home directory is the demo's own.
    """
    from krewkal.lookback.analyze import Lookback  # noqa: PLC0415
    from krewkal.lookback.demo import DEMO_HOME, DEMO_SOURCES, scan_demo  # noqa: PLC0415
    from krewkal.lookback.report import build_doc  # noqa: PLC0415

    now = _now()
    since = now - timedelta(days=args.days)
    lookback = Lookback(krewkal_home=str(home.root), user_home=DEMO_HOME, now=now)
    stats = scan_demo(lookback.add, since=since, now=now)
    doc = build_doc(
        lookback, stats, since=since, until=now, days=args.days, sources=DEMO_SOURCES, demo=True
    )
    _print(args, out, doc)
    return EXIT_OK


def _print(args: argparse.Namespace, out: Out, doc: dict[str, Any]) -> None:
    from krewkal.lookback.report import render_md, render_text  # noqa: PLC0415

    if args.md and not out.as_json:
        out.result(doc, render_md(doc))
    else:
        out.result(doc, render_text(doc))
