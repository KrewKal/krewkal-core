"""Kiro CLI connector (hook-events.md section 3.4).

Kiro CLI has two engines (observed on 3.5.0): v3 loads the global ``~/.kiro/hooks/*.json``
for every agent; v2 (``--no-interactive`` without ``--trust-all-tools``) ignores those and
runs only the hooks in the agent file. So the connector writes both:

- ``~/.kiro/hooks/krewkal.json`` for v3 (or ``<workspace>/.kiro/hooks/krewkal.json`` at
  project scope, v3 only);
- ``~/.kiro/agents/krewkal.json``, an agent in the universal format both engines load,
  with the same hooks, set as the default agent in ``~/.kiro/settings/cli.json``
  (``chat.defaultAgent``). The previous default is kept and restored on disconnect.

Kiro fails open on exit 1, a timeout and a crash, so the shim always denies with exit 2
(render.py). The connector passes the v3 event names to the shim for both engines.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from krewkal.connectors.common import (
    CONTEXT_TIMEOUT_S,
    LEVEL_ADVISORY,
    LEVEL_GUARDED,
    LEVEL_NONE,
    OBSERVE_TIMEOUT_S,
    POLICY_TIMEOUT_S,
    SHIM_MARKER,
    Change,
    Check,
    ConnectorError,
    Env,
    apply_json,
    is_ours,
    mcp_server_entry,
    read_json,
    shim_command,
    tool_version,
)

TOOL = "kiro_cli"
AGENT = "krewkal"
HOOK_FILE = "krewkal.json"
DEFAULT_KEY = "chat.defaultAgent"
LIVE_TESTED = True

#: (v3 trigger, v2 agent-file trigger, shim path, timeout, matcher)
_HOOKS: tuple[tuple[str, str, str, int, str | None], ...] = (
    ("PreToolUse", "preToolUse", "policy", POLICY_TIMEOUT_S, "*"),
    ("PostToolUse", "postToolUse", "observe", OBSERVE_TIMEOUT_S, "*"),
    ("SessionStart", "agentSpawn", "context", CONTEXT_TIMEOUT_S, None),
    ("UserPromptSubmit", "userPromptSubmit", "observe", OBSERVE_TIMEOUT_S, None),
    ("Stop", "stop", "observe", OBSERVE_TIMEOUT_S, None),
)


def kiro_dir(env: Env) -> Path:
    """``~/.kiro``."""
    return env.user_home / ".kiro"


def global_hooks_path(env: Env, scope: str = "user") -> Path:
    """The v3 hook file KrewKal owns."""
    if scope == "project":
        if env.workspace is None:
            raise ConnectorError("project scope needs a workspace")
        return env.workspace / ".kiro" / "hooks" / HOOK_FILE
    return kiro_dir(env) / "hooks" / HOOK_FILE


def agent_path(env: Env) -> Path:
    """The v2 agent file KrewKal owns."""
    return kiro_dir(env) / "agents" / f"{AGENT}.json"


def settings_path(env: Env) -> Path:
    """Kiro CLI global settings."""
    return kiro_dir(env) / "settings" / "cli.json"


def mcp_path(env: Env) -> Path:
    """Global MCP config, loaded by both engines."""
    return kiro_dir(env) / "settings" / "mcp.json"


def v3_hooks_doc(env: Env) -> dict[str, Any]:
    """``{version: v1, hooks: [...]}`` with PascalCase triggers."""
    hooks = []
    for trigger, _v2, path, timeout, matcher in _HOOKS:
        entry: dict[str, Any] = {
            "name": f"krewkal-{trigger}",
            "trigger": trigger,
            "action": {"type": "command", "command": shim_command(env, TOOL, trigger, path)},
            "timeout": timeout,
        }
        if matcher is not None:
            entry["matcher"] = ".*"
        hooks.append(entry)
    return {"version": "v1", "hooks": hooks}


def agent_doc(env: Env) -> dict[str, Any]:
    """The ``krewkal`` agent: Kiro's defaults plus KrewKal hooks, in the universal format."""
    hooks = []
    for trigger, v2, path, timeout, matcher in _HOOKS:
        entry: dict[str, Any] = {
            "name": f"{v2}-krewkal",
            "trigger": v2,
            "action": {"type": "command", "command": shim_command(env, TOOL, trigger, path)},
            "timeout": timeout,
        }
        if matcher is not None:
            entry["matcher"] = matcher
        hooks.append(entry)
    doc: dict[str, Any] = {
        "name": AGENT,
        "description": "Kiro's default tools with KrewKal policy hooks (written by krewkal "
        "connect kiro; removed by krewkal disconnect kiro).",
        "prompt": None,
        "mcpServers": {"krewkal": mcp_server_entry(env, TOOL)} if env.mcp else {},
        "tools": ["*"],
        "allowedTools": [],
        "includeMcpJson": True,
        "hooks": hooks,
    }
    return doc


def connect(env: Env, *, scope: str, dry_run: bool) -> tuple[list[Change], dict[str, Any]]:
    """Write the v3 hook file, the v2 agent and the default-agent setting."""
    changes: list[Change] = []
    extra: dict[str, Any] = {}
    hook_doc = v3_hooks_doc(env)
    change = apply_json(
        env, TOOL, global_hooks_path(env, scope), lambda _: hook_doc, dry_run=dry_run
    )
    if change:
        changes.append(change)
    if scope == "project":
        return changes, extra
    agent = agent_doc(env)
    change = apply_json(env, TOOL, agent_path(env), lambda _: agent, dry_run=dry_run)
    if change:
        changes.append(change)
    settings = read_json(settings_path(env)) or {}
    previous = settings.get(DEFAULT_KEY)
    if previous != AGENT:
        extra["previous_default_agent"] = previous

    def set_default(doc: dict[str, Any]) -> dict[str, Any]:
        doc[DEFAULT_KEY] = AGENT
        return doc

    change = apply_json(env, TOOL, settings_path(env), set_default, dry_run=dry_run)
    if change:
        change.detail = f"{DEFAULT_KEY} = {AGENT} (was {previous!r})"
        changes.append(change)
    if env.mcp:

        def add_mcp(doc: dict[str, Any]) -> dict[str, Any]:
            servers = doc.setdefault("mcpServers", {})
            servers["krewkal"] = mcp_server_entry(env, TOOL)
            return doc

        change = apply_json(env, TOOL, mcp_path(env), add_mcp, dry_run=dry_run)
        if change:
            changes.append(change)
    return changes, extra


def disconnect(env: Env, entry: dict[str, Any], *, dry_run: bool) -> list[Change]:
    """Remove KrewKal's files and restore the previous default agent."""
    changes: list[Change] = []
    scope = str(entry.get("scope", "user"))
    workspace = entry.get("workspace")
    if scope == "project" and isinstance(workspace, str):
        target = Path(workspace) / ".kiro" / "hooks" / HOOK_FILE
    else:
        target = global_hooks_path(env)
    for path in (target, agent_path(env)) if scope != "project" else (target,):
        change = apply_json(env, TOOL, path, lambda _: None, dry_run=dry_run)
        if change:
            changes.append(change)
    if scope == "project":
        return changes
    # Kiro upgrades an agent file in place and keeps the original as <name>.json.bak
    # (observed on 3.13.0); that copy is KrewKal's too.
    kiro_backup = agent_path(env).with_name(f"{AGENT}.json.bak")
    if kiro_backup.is_file() and is_ours_file(kiro_backup):
        if not dry_run:
            kiro_backup.unlink()
        changes.append(Change(str(kiro_backup), "remove", "Kiro's copy of the KrewKal agent"))
    previous = entry.get("previous_default_agent")

    def restore(doc: dict[str, Any]) -> dict[str, Any]:
        if doc.get(DEFAULT_KEY) == AGENT:
            if isinstance(previous, str) and previous:
                doc[DEFAULT_KEY] = previous
            else:
                doc.pop(DEFAULT_KEY, None)
        return doc

    if settings_path(env).exists():
        change = apply_json(env, TOOL, settings_path(env), restore, dry_run=dry_run)
        if change:
            change.action = "restore"
            change.detail = f"{DEFAULT_KEY} back to {previous!r}"
            changes.append(change)

    def drop_mcp(doc: dict[str, Any]) -> dict[str, Any]:
        servers = doc.get("mcpServers")
        if isinstance(servers, dict):
            servers.pop("krewkal", None)
        return doc

    if mcp_path(env).exists():
        change = apply_json(env, TOOL, mcp_path(env), drop_mcp, dry_run=dry_run)
        if change:
            changes.append(change)
    return changes


def is_ours_file(path: Path) -> bool:
    """True when a file holds a KrewKal shim command."""
    try:
        return SHIM_MARKER in path.read_text(encoding="utf-8")
    except OSError:
        return False


def detect(env: Env) -> bool:
    """Kiro CLI is installed when ``kiro-cli`` was found."""
    return env.bin("kiro-cli") is not None


def _ours_in(doc: dict[str, Any] | None, trigger: str) -> list[dict[str, Any]]:
    hooks = (doc or {}).get("hooks")
    if not isinstance(hooks, list):
        return []
    return [
        h
        for h in hooks
        if isinstance(h, dict)
        and h.get("trigger") == trigger
        and isinstance(h.get("action"), dict)
        and is_ours(h["action"].get("command"))
    ]


def _safe(path: Path) -> dict[str, Any] | None:
    try:
        return read_json(path)
    except ConnectorError:
        return None


def doctor(env: Env, entry: dict[str, Any] | None) -> tuple[str, list[Check]]:
    """Kiro CLI level: guarded at best (fails open on exit 1, timeout and crash)."""
    if entry is None:
        return LEVEL_NONE, [Check("connected", "warn", "not connected; run krewkal connect kiro")]
    checks: list[Check] = []
    level = LEVEL_GUARDED
    version = tool_version(env, "kiro-cli")
    checks.append(Check("version", "ok" if version else "warn", version or "kiro-cli not found"))
    scope = str(entry.get("scope", "user"))
    workspace = entry.get("workspace")
    hook_file = (
        Path(workspace) / ".kiro" / "hooks" / HOOK_FILE
        if scope == "project" and isinstance(workspace, str)
        else global_hooks_path(env)
    )
    if _ours_in(_safe(hook_file), "PreToolUse"):
        checks.append(Check("v3 hooks", "ok", f"PreToolUse in {hook_file}"))
    else:
        level = LEVEL_ADVISORY
        checks.append(Check("v3 hooks", "fail", f"no KrewKal PreToolUse hook in {hook_file}"))
    if scope == "user":
        if _ours_in(_safe(agent_path(env)), "preToolUse"):
            checks.append(Check("v2 agent", "ok", f"preToolUse in {agent_path(env)}"))
        else:
            checks.append(Check("v2 agent", "fail", f"{agent_path(env)} lost its KrewKal hooks"))
            level = LEVEL_ADVISORY
        default = (_safe(settings_path(env)) or {}).get(DEFAULT_KEY)
        if default != AGENT:
            checks.append(
                Check(
                    "default agent",
                    "warn",
                    f"{DEFAULT_KEY} is {default!r}: headless "
                    "runs without --trust-all-tools (v2) are not checked unless "
                    "they use --agent krewkal",
                )
            )
        else:
            checks.append(Check("default agent", "ok", AGENT))
    checks.append(
        Check(
            "fail-open",
            "warn",
            "Kiro CLI fails open: it runs the tool when a hook exits 1, crashes or "
            "times out; KrewKal denies with exit 2, but a killed or slow shim lets calls "
            "through unchecked",
        )
    )
    checks.append(
        Check(
            "workspace trust",
            "warn",
            "[verify] Kiro v3 turns all hooks off in an "
            "untrusted workspace; answer yes to 'Trust this workspace?'",
        )
    )
    return level, checks
