"""Codex CLI connector: configuration only, not live-tested (hook-events.md section 3.2).

Writes ``$CODEX_HOME/hooks.json`` (default ``~/.codex/hooks.json``), or
``<workspace>/.codex/hooks.json`` at project scope, in the documented form
``{"hooks": {"<Event>": [{"matcher", "hooks": [{type, command, timeout}]}]}}``. Codex
skips new or changed non-managed hooks until the person trusts their hash with
``/hooks``, so ``doctor`` always reminds the person to do that. The MCP server goes into
``config.toml`` as a delimited ``[mcp_servers.krewkal]`` block when this build has one.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from krewkal.connectors.common import (
    CONTEXT_TIMEOUT_S,
    LEVEL_ADVISORY,
    LEVEL_GUARDED,
    LEVEL_NONE,
    OBSERVE_TIMEOUT_S,
    POLICY_TIMEOUT_S,
    Change,
    Check,
    ConnectorError,
    Env,
    apply_json,
    backup,
    count_ours,
    read_json,
    shim_command,
    strip_ours_from_matchers,
    write_text,
)

TOOL = "codex"
LIVE_TESTED = False
BEGIN = "# BEGIN krewkal (written by krewkal connect codex; do not edit)"
END = "# END krewkal"

_HOOKS: tuple[tuple[str, str, int, str | None], ...] = (
    ("PreToolUse", "policy", POLICY_TIMEOUT_S, ".*"),
    ("PostToolUse", "observe", OBSERVE_TIMEOUT_S, ".*"),
    ("SessionStart", "context", CONTEXT_TIMEOUT_S, None),
    ("UserPromptSubmit", "observe", OBSERVE_TIMEOUT_S, None),
    ("SubagentStart", "observe", OBSERVE_TIMEOUT_S, None),
    ("SubagentStop", "observe", OBSERVE_TIMEOUT_S, None),
)


def codex_home(env: Env) -> Path:
    """``CODEX_HOME`` or ``~/.codex``."""
    override = os.environ.get("CODEX_HOME")
    return Path(override) if override else env.user_home / ".codex"


def hooks_path(env: Env, scope: str = "user", workspace: str | None = None) -> Path:
    """The hooks file for a scope."""
    if scope == "project":
        root = Path(workspace) if workspace else env.workspace
        if root is None:
            raise ConnectorError("project scope needs a workspace")
        return root / ".codex" / "hooks.json"
    return codex_home(env) / "hooks.json"


def _strip(doc: dict[str, Any]) -> dict[str, Any]:
    hooks = doc.get("hooks")
    if not isinstance(hooks, dict):
        return doc
    for event in list(hooks):
        kept = strip_ours_from_matchers(hooks[event])
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    return doc


def mcp_block(env: Env) -> str:
    """The ``config.toml`` block for the MCP server."""
    args = ["-I", "-m", "krewkal", "mcp", "--tool", TOOL]
    return "\n".join(
        [
            BEGIN,
            "[mcp_servers.krewkal]",
            f"command = {json.dumps(env.python)}",
            f"args = {json.dumps(args)}",
            f"env = {{ KREWKAL_HOME = {json.dumps(str(env.kk_home))} }}",
            END,
            "",
        ]
    )


def _without_block(text: str) -> str:
    if BEGIN not in text:
        return text
    head, _, rest = text.partition(BEGIN)
    _, _, tail = rest.partition(END)
    return (head.rstrip("\n") + "\n" + tail.lstrip("\n")).lstrip("\n")


def connect(env: Env, *, scope: str, dry_run: bool) -> tuple[list[Change], dict[str, Any]]:
    """Write the hooks file (and the MCP block)."""

    def add(doc: dict[str, Any]) -> dict[str, Any]:
        hooks = doc.get("hooks")
        if hooks is not None and not isinstance(hooks, dict):
            raise ConnectorError(f"{hooks_path(env, scope)}: 'hooks' is not an object")
        doc = _strip(doc)
        hooks = doc.setdefault("hooks", {})
        for event, path, timeout, matcher in _HOOKS:
            group: dict[str, Any] = {
                "hooks": [
                    {
                        "type": "command",
                        "command": shim_command(env, TOOL, event, path),
                        "timeout": timeout,
                    }
                ]
            }
            if matcher is not None:
                group["matcher"] = matcher
            hooks.setdefault(event, []).append(group)
        return doc

    changes: list[Change] = []
    change = apply_json(env, TOOL, hooks_path(env, scope), add, dry_run=dry_run)
    if change:
        change.detail += " (configuration only: not live-tested)"
        changes.append(change)
    if env.mcp and scope == "user":
        config = codex_home(env) / "config.toml"
        text = config.read_text(encoding="utf-8") if config.exists() else ""
        updated = _without_block(text).rstrip("\n")
        updated = (updated + "\n\n" if updated else "") + mcp_block(env)
        if updated != text:
            if not dry_run:
                backup(env, TOOL, config)
                write_text(config, updated, mode=0o600)
            changes.append(Change(str(config), "update" if text else "create", "mcp_servers"))
    return changes, {}


def disconnect(env: Env, entry: dict[str, Any], *, dry_run: bool) -> list[Change]:
    """Remove KrewKal's hooks and MCP block."""
    changes: list[Change] = []
    workspace = entry.get("workspace")
    path = hooks_path(
        env, str(entry.get("scope", "user")), workspace if isinstance(workspace, str) else None
    )
    if path.exists():

        def drop(doc: dict[str, Any]) -> dict[str, Any] | None:
            doc = _strip(doc)
            return None if doc == {"hooks": {}} else doc

        change = apply_json(env, TOOL, path, drop, dry_run=dry_run)
        if change:
            changes.append(change)
    config = codex_home(env) / "config.toml"
    if config.exists():
        text = config.read_text(encoding="utf-8")
        updated = _without_block(text)
        if updated != text:
            if not dry_run:
                backup(env, TOOL, config)
                write_text(config, updated, mode=0o600)
            changes.append(Change(str(config), "update", "removed mcp_servers.krewkal"))
    return changes


def detect(env: Env) -> bool:
    """Codex is installed when ``codex`` was found."""
    return env.bin("codex") is not None


def doctor(env: Env, entry: dict[str, Any] | None) -> tuple[str, list[Check]]:
    """Codex level: guarded by configuration; never live-tested here."""
    if entry is None:
        return LEVEL_NONE, [Check("connected", "warn", "not connected; run krewkal connect codex")]
    workspace = entry.get("workspace")
    path = hooks_path(
        env, str(entry.get("scope", "user")), workspace if isinstance(workspace, str) else None
    )
    try:
        doc = read_json(path) or {}
    except ConnectorError as exc:
        return LEVEL_ADVISORY, [Check("hooks.json", "fail", str(exc))]
    checks: list[Check] = []
    level = LEVEL_GUARDED
    raw_hooks = doc.get("hooks")
    hooks: dict[str, Any] = raw_hooks if isinstance(raw_hooks, dict) else {}
    if count_ours(hooks.get("PreToolUse")):
        checks.append(Check("policy hook", "ok", f"PreToolUse in {path}"))
    else:
        level = LEVEL_ADVISORY
        checks.append(Check("policy hook", "fail", f"no KrewKal PreToolUse hook in {path}"))
    checks.append(
        Check(
            "trust",
            "warn",
            "Codex skips new or changed hooks until you trust them: "
            "open codex and review them with /hooks",
        )
    )
    checks.append(
        Check(
            "live test", "warn", "configuration only: the Codex connector has not been live-tested"
        )
    )
    return level, checks
