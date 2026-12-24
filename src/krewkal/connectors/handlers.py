"""Daemon methods ``connector.connect``, ``connector.disconnect`` and ``uninstall``.

local-api.md section 3: these are served to ``cli`` clients on the admin socket only, and
each one runs the human-presence check before it changes anything (``dry_run`` does not
need it). One presence check covers every tool in one call, so ``krewkal init`` asks the
person once before it edits any other tool's settings ("install and forget").

The CLI finds tool binaries on the person's PATH and passes their absolute paths; the
daemon checks each one is an existing executable file with the expected name and shows
them in the presence prompt. A ``tool.connected`` record is written for every tool
connected or disconnected.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from krewkal.connectors import registry, state
from krewkal.connectors.common import ConnectorError, Env
from krewkal.core.errors import ApiError
from krewkal.core.seams import Actor

if TYPE_CHECKING:
    from krewkal.core.daemon import Context, Daemon, Handler

LABELS: Mapping[str, str] = {
    "claude_code": "Claude Code",
    "kiro_cli": "Kiro CLI",
    "kiro_crew": "Kiro Crew",
    "cursor": "Cursor",
    "codex": "Codex",
}
STOP_DELAY_S = 0.5


def _abs_path(value: Any, field: str) -> Path:
    if not isinstance(value, str) or not value or len(value) > 1024 or "\0" in value:
        raise ApiError("invalid_params", f"{field} must be an absolute path", field=field)
    path = Path(value)
    if not path.is_absolute():
        raise ApiError("invalid_params", f"{field} must be an absolute path", field=field)
    return path


def _bins(params: dict[str, Any]) -> dict[str, str]:
    raw = params.get("bins", {})
    if not isinstance(raw, dict):
        raise ApiError("invalid_params", "bins must be an object", field="bins")
    found: dict[str, str] = {}
    for name, value in raw.items():
        if name not in registry.BINARIES:
            raise ApiError("invalid_params", f"unknown binary {str(name)[:32]}", field="bins")
        path = _abs_path(value, f"bins.{name}")
        if path.name != name or not path.is_file() or not os.access(path, os.X_OK):
            raise ApiError(
                "invalid_params", f"bins.{name} is not the {name} executable", field="bins"
            )
        found[name] = str(path)
    return found


def _tools(params: dict[str, Any], *, required: bool = True) -> list[str]:
    raw = params.get("tools")
    if raw is None and isinstance(params.get("tool"), str):
        raw = [params["tool"]]
    if raw is None:
        if required:
            raise ApiError("invalid_params", "tools is required", field="tools")
        return []
    if not isinstance(raw, list) or not raw or len(raw) > 8:
        raise ApiError("invalid_params", "tools must be a non-empty list", field="tools")
    tools: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise ApiError("invalid_params", "tools must be strings", field="tools")
        try:
            tool = registry.resolve(item)
        except ConnectorError as exc:
            raise ApiError("invalid_params", str(exc), field="tools") from exc
        if tool not in tools:
            tools.append(tool)
    return tools


def build_env(daemon: Daemon, params: dict[str, Any]) -> Env:
    """The connector environment for one call."""
    workspace = params.get("workspace")
    crew = params.get("kirocrew_home")
    return Env(
        user_home=Path.home(),
        kk_home=daemon.home.root,
        python=sys.executable,
        bins=_bins(params),
        workspace=_abs_path(workspace, "workspace") if workspace is not None else None,
        kirocrew_home=_abs_path(crew, "kirocrew_home") if crew is not None else None,
        mcp=registry.mcp_available(),
    )


def _scope(params: dict[str, Any]) -> str:
    scope = params.get("scope", "user")
    if scope not in ("user", "project"):
        raise ApiError("invalid_params", "scope must be user or project", field="scope")
    if scope == "project" and params.get("workspace") is None:
        raise ApiError("invalid_params", "project scope needs a workspace", field="workspace")
    return str(scope)


def _record(daemon: Daemon, ctx: Context, tool: str, action: str, files: list[str]) -> None:
    attrs: dict[str, Any] = {
        "krewkal.connector.tool": tool,
        "krewkal.connector.action": action,
        "krewkal.connector.files": [f[-128:] for f in files[:32]],
    }
    actor = Actor(kind="person", os_user=ctx.os_user[:64]).to_dict()
    try:
        daemon.records.append("tool.connected", actor=actor, attrs=attrs)
    except Exception as exc:
        raise ApiError("recorder_unavailable", "the record could not be written") from exc


def _presence(  # noqa: PLR0913, PLR0917 - one prompt description
    daemon: Daemon, ctx: Context, action: str, tools: list[str], env: Env, summary: str
) -> None:
    daemon.runs.presence.require(
        action=action,
        target=f"{action}:{','.join(tools)}",
        summary=summary,
        facts={
            "tools": tools,
            "bins": dict(sorted(env.bins.items())),
            "kirocrew_home": str(env.kirocrew_home) if env.kirocrew_home else None,
            "workspace": str(env.workspace) if env.workspace else None,
        },
        client_kind=ctx.client_kind,
        peer_pid=ctx.peer.pid,
    )


def _same_place(
    tool: str, before: dict[str, Any] | None, scope: str, workspace: str | None
) -> None:
    """Refuse to connect a tool somewhere other than where it is already connected.

    The state holds one entry per tool. Connecting a tool at a second scope (or a second
    workspace) would replace the entry, and a later disconnect or uninstall would leave the
    first scope's fail-closed hooks behind, pointing at a KrewKal that is gone.
    """
    if before is None:
        return
    old_scope = str(before.get("scope", "user"))
    old_workspace = before.get("workspace") if old_scope == "project" else None
    if old_scope != scope or old_workspace != workspace:
        where = f"{old_scope} scope" + (f" in {old_workspace}" if old_workspace else "")
        raise ConnectorError(
            f"{LABELS[tool]} is already connected at {where}; run krewkal disconnect {tool} first"
        )


def _keep_restore_facts(before: dict[str, Any] | None, extra: dict[str, Any]) -> None:
    """Carry what a disconnect must restore across a reconnect.

    A second connect sees KrewKal's own value in place (for example Kiro's default agent is
    already ``krewkal``), so only the first connect knows the person's value.
    """
    if before is not None and "previous_default_agent" in before:
        extra.setdefault("previous_default_agent", before["previous_default_agent"])


def plan_connect(env: Env, tools: list[str], scope: str) -> dict[str, Any]:
    """What ``connector.connect`` would change, without changing anything.

    The daemon answers a ``dry_run`` request with this, and ``krewkal connect --dry-run``
    calls it in the CLI process, so a dry run needs no daemon and lists the same edits.
    """
    results = []
    known = state.load(env.kk_home)
    workspace = str(env.workspace) if scope == "project" and env.workspace else None
    for tool in tools:
        connector = registry.CONNECTORS[tool]
        item: dict[str, Any] = {"tool": tool, "live_tested": connector.live_tested}
        try:
            _same_place(tool, known.get(tool), scope, workspace)
            changes, _extra = connector.connect(env, scope=scope, dry_run=True)
        except ConnectorError as exc:
            item.update(ok=False, error=str(exc), files_changed=[], level="not connected")
            results.append(item)
            continue
        files = [c.path for c in changes if c.action != "run"]
        item.update(ok=True, changes=[c.to_json() for c in changes], files_changed=files)
        results.append(item)
    return {"dry_run": True, "scope": scope, "mcp": env.mcp, "results": results}


def connector_connect(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``connector.connect``: write every listed tool's hooks after one presence check."""
    tools = _tools(params)
    scope = _scope(params)
    dry_run = params.get("dry_run") is True
    env = build_env(daemon, params)
    if dry_run:
        return plan_connect(env, tools, scope)
    names = ", ".join(LABELS[t] for t in tools)
    _presence(
        daemon,
        ctx,
        "connect",
        tools,
        env,
        f"Let KrewKal add its hooks to the settings of: {names} ({scope} scope)",
    )
    results = []
    known = state.load(env.kk_home)
    workspace = str(env.workspace) if scope == "project" and env.workspace else None
    for tool in tools:
        connector = registry.CONNECTORS[tool]
        item: dict[str, Any] = {"tool": tool, "live_tested": connector.live_tested}
        before = known.get(tool)
        try:
            _same_place(tool, before, scope, workspace)
            changes, extra = connector.connect(env, scope=scope, dry_run=False)
        except ConnectorError as exc:
            item.update(ok=False, error=str(exc), files_changed=[], level="not connected")
            results.append(item)
            continue
        files = [c.path for c in changes if c.action != "run"]
        item.update(ok=True, changes=[c.to_json() for c in changes], files_changed=files)
        _keep_restore_facts(before, extra)
        entry = {
            "scope": scope,
            "workspace": workspace,
            "connected_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "live_tested": connector.live_tested,
            "files": files,
            **extra,
        }
        state.put(env.kk_home, tool, entry)
        _record(daemon, ctx, tool, "connect", files)
        level, checks = connector.doctor(env, entry)
        item.update(level=level, checks=[c.to_json() for c in checks])
        results.append(item)
    return {"dry_run": False, "scope": scope, "mcp": env.mcp, "results": results}


def connector_disconnect(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``connector.disconnect``: remove only what connect wrote."""
    dry_run = params.get("dry_run") is True
    env = build_env(daemon, params)
    known = state.load(env.kk_home)
    tools = _tools(params, required=False) or list(known)
    if not tools:
        return {"dry_run": dry_run, "results": []}
    if not dry_run:
        names = ", ".join(LABELS[t] for t in tools)
        _presence(daemon, ctx, "disconnect", tools, env, f"Remove KrewKal's hooks from: {names}")
    return {
        "dry_run": dry_run,
        "results": _disconnect_all(daemon, ctx, env, tools, known, dry_run=dry_run),
    }


def _disconnect_all(  # noqa: PLR0913 - keyword-only options
    daemon: Daemon,
    ctx: Context,
    env: Env,
    tools: list[str],
    known: dict[str, dict[str, Any]],
    *,
    dry_run: bool,
) -> list[dict[str, Any]]:
    results = []
    for tool in tools:
        entry = known.get(tool, {"scope": "user"})
        try:
            changes = registry.CONNECTORS[tool].disconnect(env, entry, dry_run=dry_run)
        except ConnectorError as exc:
            results.append({"tool": tool, "ok": False, "error": str(exc), "files_changed": []})
            continue
        files = [c.path for c in changes if c.action != "run"]
        if not dry_run:
            state.drop(env.kk_home, tool)
            _record(daemon, ctx, tool, "disconnect", files)
        results.append(
            {
                "tool": tool,
                "ok": True,
                "changes": [c.to_json() for c in changes],
                "files_changed": files,
            }
        )
    return results


def uninstall(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``uninstall``: disconnect every tool, then stop the daemon.

    The CLI removes the user service and, unless ``--keep-data``, the KrewKal home after
    the daemon has stopped (the store is open until then).
    """
    keep_data = params.get("keep_data") is True
    env = build_env(daemon, params)
    known = state.load(env.kk_home)
    tools = list(known)
    _presence(
        daemon,
        ctx,
        "uninstall",
        tools or ["none"],
        env,
        "Uninstall KrewKal: remove its hooks from every tool and stop the daemon"
        + ("" if keep_data else ", then delete its data"),
    )
    results = _disconnect_all(daemon, ctx, env, tools, known, dry_run=False)
    _record(daemon, ctx, "none", "uninstall", [])
    timer = threading.Timer(STOP_DELAY_S, daemon.request_stop)
    timer.daemon = True
    timer.start()
    return {"results": results, "keep_data": keep_data, "stopping": True}


def doctor_fix(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``doctor.fix``: rewrite what ``connect`` owns for the connected tools.

    Presence first, then each connected tool (or the listed ones) is connected again at
    its recorded scope, which restores missing hooks, ``failClosed``, ``onFailure`` and the
    plugin pin. It never touches settings KrewKal does not own, so it does not clear
    ``disableAllHooks``; ``doctor`` names the file for the person to fix.
    """
    env = build_env(daemon, params)
    known = state.load(env.kk_home)
    tools = _tools(params, required=False) or list(known)
    _presence(
        daemon,
        ctx,
        "doctor_fix",
        tools or ["none"],
        env,
        "Repair KrewKal hooks for: " + (", ".join(LABELS[t] for t in tools) or "nothing"),
    )
    repaired: list[str] = []
    errors: list[dict[str, str]] = []
    for tool in tools:
        entry = known.get(tool, {"scope": "user"})
        scope = str(entry.get("scope", "user"))
        workspace = entry.get("workspace")
        tool_env = env
        if scope == "project" and isinstance(workspace, str):
            tool_env = Env(**{**env.__dict__, "workspace": Path(workspace)})
        if isinstance(entry.get("kirocrew_home"), str) and env.kirocrew_home is None:
            tool_env = Env(**{**tool_env.__dict__, "kirocrew_home": Path(entry["kirocrew_home"])})
        try:
            changes, extra = registry.CONNECTORS[tool].connect(tool_env, scope=scope, dry_run=False)
        except ConnectorError as exc:
            errors.append({"tool": tool, "error": str(exc)})
            continue
        _keep_restore_facts(entry, extra)
        files = [c.path for c in changes if c.action != "run"]
        state.put(env.kk_home, tool, {**entry, **extra, "files": files or entry.get("files", [])})
        _record(daemon, ctx, tool, "repair", files)
        if changes:
            repaired.append(tool)
    return {"repaired": repaired, "errors": errors}


HANDLERS: Mapping[str, Handler] = {
    "doctor.fix": doctor_fix,
    "connector.connect": connector_connect,
    "connector.disconnect": connector_disconnect,
    "uninstall": uninstall,
}
