"""Entry point for the ``krewkal`` command.

Built so far: ``--help``, ``--version`` and ``verify``. The other commands in
docs/contracts/cli.md are listed in the help text as planned and are added as each one
is built.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from krewkal import __version__
from krewkal.recorder.cli import add_verify_parser

DESCRIPTION = (
    "Shared run memory, guardrails and a signed flight recorder for multi-agent coding "
    "workflows. In development: only verify is implemented."
)

EPILOG = (
    "Planned commands (docs/contracts/cli.md): init, connect, disconnect, run, board, "
    "policy, approve, deny, alerts, export, doctor, judge, box, console, recorder, "
    "uninstall, mcp, hook. See docs/STATUS.md for what is built."
)


def build_parser() -> argparse.ArgumentParser:
    """Return the top-level argument parser."""
    parser = argparse.ArgumentParser(prog="krewkal", description=DESCRIPTION, epilog=EPILOG)
    parser.add_argument("--version", action="version", version=f"krewkal {__version__}")
    subparsers = parser.add_subparsers(dest="command", metavar="<command>")
    add_verify_parser(subparsers)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments and run. Returns a process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    handler = getattr(args, "handler", None)
    if handler is None:
        parser.print_help()
        return 0
    result: int = handler(args)
    return result
