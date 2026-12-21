"""The connector table: tool names, aliases, detection, connect, disconnect, doctor.

Tool names are the hook-event tool names (``claude_code``, ``codex``, ``cursor``,
``kiro_cli``, ``kiro_crew``). The CLI also accepts the short names people type:
``claude``, ``kiro``, ``kirocrew``.
"""

from __future__ import annotations

import importlib.util
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import ModuleType
from typing import Any

from krewkal.connectors import claude_code, codex, cursor, kiro_cli, kiro_crew, state
from krewkal.connectors.common import Change, Check, ConnectorError, Env

ALIASES: Mapping[str, str] = {
    "claude": "claude_code",
    "claude-code": "claude_code",
    "claude_code": "claude_code",
    "kiro": "kiro_cli",
    "kiro-cli": "kiro_cli",
    "kiro_cli": "kiro_cli",
    "kirocrew": "kiro_crew",
    "kiro-crew": "kiro_crew",
    "kiro_crew": "kiro_crew",
    "cursor": "cursor",
    "codex": "codex",
}
#: Binaries the CLI looks up on the person's PATH and passes to the daemon.
BINARIES: tuple[str, ...] = ("claude", "kiro-cli", "kirocrew", "cursor-agent", "codex", "git")


@dataclass(frozen=True)
class Connector:
    """One tool's connector functions."""

    tool: str
    module: ModuleType
    scopes: tuple[str, ...]
    live_tested: bool

    def detect(self, env: Env) -> bool:
        """True when the tool looks installed."""
        fn: Callable[[Env], bool] = self.module.detect
        return fn(env)

    def connect(
        self, env: Env, *, scope: str, dry_run: bool
    ) -> tuple[list[Change], dict[str, Any]]:
        """Write the tool's hook settings."""
        if scope not in self.scopes:
            raise ConnectorError(f"{self.tool} supports scope {', '.join(self.scopes)}")
        result: tuple[list[Change], dict[str, Any]] = self.module.connect(
            env, scope=scope, dry_run=dry_run
        )
        return result

    def disconnect(self, env: Env, entry: dict[str, Any], *, dry_run: bool) -> list[Change]:
        """Remove what connect wrote."""
        result: list[Change] = self.module.disconnect(env, entry, dry_run=dry_run)
        return result

    def doctor(self, env: Env, entry: dict[str, Any] | None) -> tuple[str, list[Check]]:
        """The level and the findings."""
        result: tuple[str, list[Check]] = self.module.doctor(env, entry)
        return result


CONNECTORS: Mapping[str, Connector] = {
    c.tool: c
    for c in (
        Connector("claude_code", claude_code, ("user",), claude_code.LIVE_TESTED),
        Connector("kiro_cli", kiro_cli, ("user", "project"), kiro_cli.LIVE_TESTED),
        Connector("kiro_crew", kiro_crew, ("user",), kiro_crew.LIVE_TESTED),
        Connector("cursor", cursor, ("user", "project"), cursor.LIVE_TESTED),
        Connector("codex", codex, ("user", "project"), codex.LIVE_TESTED),
    )
}


def resolve(name: str) -> str:
    """The tool name for a name or alias; raises :class:`ConnectorError`."""
    tool = ALIASES.get(name.strip().lower())
    if tool is None:
        raise ConnectorError(
            f"unknown tool {name!r}; use one of claude, kiro, kirocrew, cursor, codex"
        )
    return tool


def mcp_available() -> bool:
    """True when this build has the stdio MCP server (``krewkal mcp``)."""
    try:
        return importlib.util.find_spec("krewkal.mcp.server") is not None
    except (ImportError, ValueError):
        return False


def detected(env: Env) -> list[str]:
    """Tools that look installed on this machine, in table order."""
    return [tool for tool, c in CONNECTORS.items() if c.detect(env)]


def connected(env: Env) -> dict[str, dict[str, Any]]:
    """Tools KrewKal connected, from the state file."""
    return state.load(env.kk_home)
