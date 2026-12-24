"""Entry point for the ``krewkal`` command (docs/contracts/cli.md).

Built so far: ``init``, ``connect``, ``disconnect``, ``uninstall``,
``run start|status|pause|kill|resume|end``, ``policy``, ``approve``, ``deny``, ``board``,
``verify``, ``doctor``, ``hook`` (the shim) and ``mcp`` (the stdio MCP server). Commands
talk to the daemon over the
admin socket, except ``hook`` (decision socket, its own fast path), ``doctor`` without
``--fix`` and ``run kill`` with the daemon down (kill file only).

Commands marked P in the contract run the human-presence check inside the daemon. The CLI
never asks y/n on stdin and cannot pass a presence result.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence

HOOK_COMMAND = "hook"
MCP_COMMAND = "mcp"
STATUSLINE_COMMAND = "statusline"
#: Arguments that need the full parser: subcommands and help.
STATUSLINE_PARSED = frozenset({"install", "remove", "show", "-h", "--help", "--print", "--json"})


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments and run. Returns a process exit code."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == [HOOK_COMMAND] and args[1:] in (["-h"], ["--help"]):
        # A person asking for help; the shim itself treats any unknown option as an error.
        from krewkal.connectors.shim.main import USAGE  # noqa: PLC0415

        sys.stdout.write(USAGE.rstrip("\n") + "\n")
        return 0
    if args[:1] == [HOOK_COMMAND]:
        # Fast path: the shim imports only the standard library and its own modules.
        from krewkal.connectors.shim.main import main as shim_main  # noqa: PLC0415

        return shim_main(args[1:])
    if args[:1] == [STATUSLINE_COMMAND] and not set(args[1:]) & STATUSLINE_PARSED:
        # Claude Code runs this after every message: standard library only, no daemon call.
        from krewkal.surfaces.statusline import main as statusline_main  # noqa: PLC0415

        return statusline_main(args[1:])
    if args[:1] == [MCP_COMMAND] and not {"-h", "--help"} & set(args[1:2]):
        # The MCP server owns stdin and stdout; nothing else may print there.
        from krewkal.mcp.server import main as mcp_main  # noqa: PLC0415

        return mcp_main(args[1:])
    from krewkal.cli.commands import run_cli  # noqa: PLC0415  (keeps the hook path fast)

    return run_cli(args)
