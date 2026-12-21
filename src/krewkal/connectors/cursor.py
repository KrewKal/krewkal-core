"""Cursor connector, for the agents window and the CLI (hook-events.md section 3.3).

Writes ``~/.cursor/hooks.json`` (user scope; the path comes from the home directory and
``CURSOR_CONFIG_DIR`` does not move it) or ``<workspace>/.cursor/hooks.json`` (project
scope; loaded only in a trusted workspace). Every policy hook carries
``failClosed: true``, because without it exit 1 fails open (observed in the CLI).

Hooks: ``preToolUse`` (policy: Shell, Read, Write, Task and ``MCP:<tool>``),
``beforeReadFile`` (policy; Cursor sends the full file content, which the shim drops and
replaces with its SHA-256 before anything leaves the process), ``postToolUse`` (observe).
A read is decided at both ``preToolUse`` and ``beforeReadFile``; both decisions are the
same rule set, so the second only repeats the first.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from krewkal.connectors import claude_code
from krewkal.connectors.common import (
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
    count_ours,
    is_ours,
    mcp_server_entry,
    read_json,
    shim_command,
    tool_version,
)

TOOL = "cursor"
LIVE_TESTED = True
POLICY_EVENTS = ("preToolUse", "beforeReadFile")
OBSERVE_EVENTS = ("postToolUse",)


def hooks_path(env: Env, scope: str = "user", workspace: str | None = None) -> Path:
    """The hooks file for a scope."""
    if scope == "project":
        root = Path(workspace) if workspace else env.workspace
        if root is None:
            raise ConnectorError("project scope needs a workspace")
        return root / ".cursor" / "hooks.json"
    return env.user_home / ".cursor" / "hooks.json"


def mcp_path(env: Env) -> Path:
    """User MCP config."""
    return env.user_home / ".cursor" / "mcp.json"


def our_entries(env: Env) -> dict[str, dict[str, Any]]:
    """KrewKal's hook entry per event."""
    entries: dict[str, dict[str, Any]] = {}
    for event in POLICY_EVENTS:
        entries[event] = {
            "command": shim_command(env, TOOL, event, "policy"),
            "failClosed": True,
            "timeout": POLICY_TIMEOUT_S,
        }
    for event in OBSERVE_EVENTS:
        entries[event] = {
            "command": shim_command(env, TOOL, event, "observe"),
            "timeout": OBSERVE_TIMEOUT_S,
        }
    return entries


def _strip(doc: dict[str, Any]) -> dict[str, Any]:
    hooks = doc.get("hooks")
    if not isinstance(hooks, dict):
        return doc
    for event in list(hooks):
        items = hooks[event]
        if not isinstance(items, list):
            continue
        kept = [h for h in items if not (isinstance(h, dict) and is_ours(h.get("command")))]
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    return doc


def connect(env: Env, *, scope: str, dry_run: bool) -> tuple[list[Change], dict[str, Any]]:
    """Add KrewKal's hooks (and MCP server) to Cursor's files."""
    mine = our_entries(env)

    def add(doc: dict[str, Any]) -> dict[str, Any]:
        hooks = doc.get("hooks")
        if hooks is not None and not isinstance(hooks, dict):
            raise ConnectorError(f"{hooks_path(env, scope)}: 'hooks' is not an object")
        doc = _strip(doc)
        doc.setdefault("version", 1)
        hooks = doc.setdefault("hooks", {})
        for event, entry in mine.items():
            hooks.setdefault(event, []).append(entry)
        return doc

    changes: list[Change] = []
    change = apply_json(env, TOOL, hooks_path(env, scope), add, dry_run=dry_run)
    if change:
        changes.append(change)
    if env.mcp and scope == "user":

        def add_mcp(doc: dict[str, Any]) -> dict[str, Any]:
            doc.setdefault("mcpServers", {})["krewkal"] = mcp_server_entry(env, TOOL)
            return doc

        change = apply_json(env, TOOL, mcp_path(env), add_mcp, dry_run=dry_run)
        if change:
            changes.append(change)
    return changes, {}


def disconnect(env: Env, entry: dict[str, Any], *, dry_run: bool) -> list[Change]:
    """Remove KrewKal's hooks and MCP server entry."""
    changes: list[Change] = []
    workspace = entry.get("workspace")
    path = hooks_path(
        env, str(entry.get("scope", "user")), workspace if isinstance(workspace, str) else None
    )

    def only_version_left(doc: dict[str, Any]) -> dict[str, Any] | None:
        doc = _strip(doc)
        hooks = doc.get("hooks")
        if hooks == {} and set(doc) <= {"version", "hooks"}:
            return None
        return doc

    if path.exists():
        change = apply_json(env, TOOL, path, only_version_left, dry_run=dry_run)
        if change:
            changes.append(change)
    if mcp_path(env).exists():

        def drop_mcp(doc: dict[str, Any]) -> dict[str, Any]:
            servers = doc.get("mcpServers")
            if isinstance(servers, dict):
                servers.pop("krewkal", None)
            return doc

        change = apply_json(env, TOOL, mcp_path(env), drop_mcp, dry_run=dry_run)
        if change:
            changes.append(change)
    return changes


def detect(env: Env) -> bool:
    """Cursor is installed when ``cursor-agent`` was found or the app or its home exists."""
    return (
        env.bin("cursor-agent") is not None
        or Path("/Applications/Cursor.app").exists()
        or (env.user_home / ".cursor").is_dir()
    )


def doctor(env: Env, entry: dict[str, Any] | None) -> tuple[str, list[Check]]:
    """Cursor level: guarded when every policy hook has ``failClosed: true``."""
    if entry is None:
        return LEVEL_NONE, [Check("connected", "warn", "not connected; run krewkal connect cursor")]
    checks: list[Check] = []
    level = LEVEL_GUARDED
    version = tool_version(env, "cursor-agent")
    if version:
        checks.append(Check("version", "ok", f"cursor-agent {version}"))
    workspace = entry.get("workspace")
    path = hooks_path(
        env, str(entry.get("scope", "user")), workspace if isinstance(workspace, str) else None
    )
    try:
        doc = read_json(path) or {}
    except ConnectorError as exc:
        return LEVEL_ADVISORY, [*checks, Check("hooks.json", "fail", str(exc))]
    raw_hooks = doc.get("hooks")
    hooks: dict[str, Any] = raw_hooks if isinstance(raw_hooks, dict) else {}
    for event in POLICY_EVENTS:
        ours = [
            h for h in hooks.get(event, []) if isinstance(h, dict) and is_ours(h.get("command"))
        ]
        if not ours:
            level = LEVEL_ADVISORY
            checks.append(Check(event, "fail", f"no KrewKal {event} hook in {path}"))
        elif not all(h.get("failClosed") is True for h in ours):
            level = LEVEL_ADVISORY
            checks.append(
                Check(
                    event,
                    "fail",
                    f"{event} hook lacks failClosed: true, so a crash "
                    "or exit 1 lets the call through",
                )
            )
        else:
            checks.append(Check(event, "ok", "failClosed: true"))
    if count_ours(hooks.get("beforeReadFile")):
        checks.append(
            Check(
                "read redaction",
                "ok",
                "beforeReadFile content is dropped by the "
                "shim; only its SHA-256 leaves the process",
            )
        )
    claude_settings = claude_code.config_dir(env) / "settings.json"
    try:
        claude_doc = read_json(claude_settings) or {}
    except ConnectorError:
        claude_doc = {}
    if count_ours(claude_doc.get("hooks")):
        checks.append(
            Check(
                "double registration",
                "warn",
                f"Cursor also runs the KrewKal hooks in "
                f"{claude_settings} (Claude-format hooks), so a Cursor call is decided "
                "twice; dedupe on cursor_version is planned",
            )
        )
    checks.append(
        Check(
            "trust",
            "warn",
            "project hooks load only in a trusted workspace; the "
            "agents window has not been live-tested",
        )
    )
    return level, checks
