"""Kiro Crew connector (hook-events.md section 3.5).

Kiro Crew 0.13.1 has one blocking hook: ``PreToolUse`` in ``<KIROCREW_HOME>/hooks.json``
(default ``~/.kiro/crew``). It fails closed: exit 2, exit 1 and a timeout all block
(observed on the gateway path). So the shim's allow answer is exit 0 with no output, and
the entry has a 10 s timeout. Crew's store keeps unknown keys and per-hook run counters
in the same file, so the connector edits only its own entry (id ``krewkal-pretool``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from krewkal.connectors.common import (
    LEVEL_ADVISORY,
    LEVEL_GUARDED,
    LEVEL_NONE,
    POLICY_TIMEOUT_S,
    Change,
    Check,
    ConnectorError,
    Env,
    apply_json,
    is_ours,
    read_json,
    shim_command,
    tool_version,
)

TOOL = "kiro_crew"
HOOK_ID = "krewkal-pretool"
LIVE_TESTED = True


def crew_home(env: Env) -> Path:
    """``KIROCREW_HOME`` as the CLI passed it, else ``~/.kiro/crew``."""
    return env.kirocrew_home or (env.user_home / ".kiro" / "crew")


def hooks_path(env: Env, entry: dict[str, Any] | None = None) -> Path:
    """Crew's ``hooks.json``."""
    if entry and isinstance(entry.get("kirocrew_home"), str):
        return Path(entry["kirocrew_home"]) / "hooks.json"
    return crew_home(env) / "hooks.json"


def hook_entry(env: Env) -> dict[str, Any]:
    """KrewKal's PreToolUse entry."""
    return {
        "id": HOOK_ID,
        "name": "krewkal-pre-tool",
        "event": "PreToolUse",
        "matcher": "*",
        "matcher_mode": "glob",
        "command": shim_command(env, TOOL, "PreToolUse", "policy"),
        "skills": [],
        "timeout": POLICY_TIMEOUT_S,
        "enabled": True,
    }


def _without_ours(doc: dict[str, Any]) -> list[Any]:
    hooks = doc.get("hooks")
    if not isinstance(hooks, list):
        return []
    return [
        h
        for h in hooks
        if not (isinstance(h, dict) and (h.get("id") == HOOK_ID or is_ours(h.get("command"))))
    ]


def connect(env: Env, *, scope: str, dry_run: bool) -> tuple[list[Change], dict[str, Any]]:
    """Add or refresh KrewKal's entry in ``hooks.json``."""
    if scope != "user":
        raise ConnectorError("Kiro Crew is connected per KIROCREW_HOME only (user scope)")
    home = crew_home(env)
    if not home.is_dir():  # a dry run reports the same refusal connect would
        raise ConnectorError(
            f"{home} does not exist; run kirocrew setup first or set KIROCREW_HOME"
        )
    mine = hook_entry(env)

    def add(doc: dict[str, Any]) -> dict[str, Any]:
        hooks = doc.get("hooks")
        if hooks is not None and not isinstance(hooks, list):
            raise ConnectorError(f"{hooks_path(env)}: 'hooks' is not a list")
        doc["hooks"] = [*_without_ours(doc), mine]
        return doc

    change = apply_json(env, TOOL, hooks_path(env), add, dry_run=dry_run)
    return ([change] if change else []), {"kirocrew_home": str(home)}


def disconnect(env: Env, entry: dict[str, Any], *, dry_run: bool) -> list[Change]:
    """Remove KrewKal's entry; leave the rest of Crew's file alone."""
    path = hooks_path(env, entry)
    if not path.exists():
        return []

    def drop(doc: dict[str, Any]) -> dict[str, Any]:
        doc["hooks"] = _without_ours(doc)
        return doc

    change = apply_json(env, TOOL, path, drop, dry_run=dry_run)
    return [change] if change else []


def detect(env: Env) -> bool:
    """Kiro Crew is installed when ``kirocrew`` was found."""
    return env.bin("kirocrew") is not None


def doctor(env: Env, entry: dict[str, Any] | None) -> tuple[str, list[Check]]:
    """Kiro Crew level: guarded (fails closed, but the file is user-editable)."""
    if entry is None:
        return LEVEL_NONE, [
            Check("connected", "warn", "not connected; run krewkal connect kirocrew")
        ]
    checks: list[Check] = []
    level = LEVEL_GUARDED
    version = tool_version(env, "kirocrew")
    checks.append(Check("version", "ok" if version else "warn", version or "kirocrew not found"))
    path = hooks_path(env, entry)
    try:
        doc = read_json(path) or {}
    except ConnectorError as exc:
        return LEVEL_ADVISORY, [*checks, Check("hooks.json", "fail", str(exc))]
    ours = [h for h in doc.get("hooks", []) if isinstance(h, dict) and h.get("id") == HOOK_ID]
    if not ours:
        level = LEVEL_ADVISORY
        checks.append(Check("policy hook", "fail", f"no KrewKal PreToolUse entry in {path}"))
    elif ours[0].get("enabled") is not True:
        level = LEVEL_ADVISORY
        checks.append(Check("policy hook", "fail", f"the KrewKal entry in {path} is disabled"))
    else:
        checks.append(Check("policy hook", "ok", f"PreToolUse in {path}, fails closed"))
    checks.append(
        Check(
            "gateway",
            "warn",
            "hooks fire on the gateway path (kirocrew spawn run); "
            "kirocrew chat without a TTY denies before hooks run",
        )
    )
    return level, checks
