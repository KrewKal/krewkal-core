"""Entry point for the ``krewkal`` command.

Only ``--help`` and ``--version`` work today. The commands in docs/contracts/cli.md are
listed in the help text as planned and are added as each one is built.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from krewkal import __version__

DESCRIPTION = (
    "Shared run memory, guardrails and a signed flight recorder for multi-agent coding "
    "workflows. In development: no subcommands are implemented yet."
)

EPILOG = (
    "Planned commands (docs/contracts/cli.md): init, connect, disconnect, run, board, "
    "policy, approve, deny, alerts, verify, export, doctor, judge, box, console, recorder, "
    "uninstall, mcp, hook. See docs/STATUS.md for what is built."
)


def build_parser() -> argparse.ArgumentParser:
    """Return the top-level argument parser."""
    parser = argparse.ArgumentParser(prog="krewkal", description=DESCRIPTION, epilog=EPILOG)
    parser.add_argument("--version", action="version", version=f"krewkal {__version__}")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments and run. Returns a process exit code."""
    parser = build_parser()
    parser.parse_args(argv)
    parser.print_help()
    return 0
