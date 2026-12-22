"""Daemon methods ``surfaces.*`` (docs/contracts/surfaces.md section 6).

- ``surfaces.status``: the notification settings, the tool that would show them, and
  whether KrewKal's status line is in Claude Code's user settings.
- ``surfaces.configure``: turn notifications on or off, lesson notifications, quiet hours
  and the end-of-run summary. Writes ``[surfaces]`` in ``config.toml`` after presence.
- ``surfaces.statusline``: add KrewKal's status line to Claude Code's user settings, or
  remove it, after presence. Never replaces a ``statusLine`` someone else set; ``dry_run``
  returns the snippet and changes nothing.
- ``surfaces.notify_test``: show one test notification (only when notifications are on).

All are ``cli`` only; the changing ones need presence (action ``surfaces_change``), like
every other change to KrewKal's config or to a tool's settings.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from krewkal.connectors.claude_code import config_dir
from krewkal.connectors.common import ConnectorError, Env, apply_json, read_json
from krewkal.connectors.handlers import build_env
from krewkal.core.config import EMPTY_CONFIG, load_config, write_config
from krewkal.core.errors import ApiError
from krewkal.core.seams import Actor
from krewkal.surfaces.notify import QUIET_HOURS, Settings, backend, system_sender
from krewkal.surfaces.watcher import SurfaceWatcher

if TYPE_CHECKING:
    from krewkal.core.daemon import Context, Daemon, Handler

ACTION = "surfaces_change"
STATUSLINE_MARKER = " -m krewkal statusline"
CONFIG_KEYS = ("notify", "notify_lessons", "run_summary", "quiet_hours")
META_CONFIG_SHA = "config_sha256"


def watcher(daemon: Daemon) -> SurfaceWatcher | None:
    """The daemon's watcher, once the daemon has started."""
    found = getattr(daemon, "surfaces", None)
    return found if isinstance(found, SurfaceWatcher) else None


def statusline_command(env: Env) -> str:
    """The command Claude Code runs: the daemon's interpreter, isolated, with the home."""
    from shlex import quote  # noqa: PLC0415

    argv = [env.python, "-I", "-m", "krewkal", "statusline", "--home", str(env.kk_home)]
    return " ".join(quote(a) for a in argv)


def statusline_entry(env: Env) -> dict[str, Any]:
    """The ``statusLine`` value KrewKal writes."""
    return {"type": "command", "command": statusline_command(env), "padding": 0}


def is_ours(value: object) -> bool:
    """True for a ``statusLine`` value that runs ``krewkal statusline``."""
    return isinstance(value, dict) and STATUSLINE_MARKER in str(value.get("command", ""))


def settings_path(env: Env) -> Path:
    """Claude Code's user settings file."""
    return config_dir(env) / "settings.json"


def _snippet(entry: dict[str, Any]) -> str:
    return json.dumps({"statusLine": entry}, indent=2, ensure_ascii=True)


def _record(daemon: Daemon, ctx: Context, action: str, files: list[str]) -> None:
    attrs: dict[str, Any] = {
        "krewkal.connector.tool": "claude_code" if action.startswith("statusline") else "krewkal",
        "krewkal.connector.action": action,
        "krewkal.connector.files": [f[-128:] for f in files[:32]],
    }
    actor = Actor(kind="person", os_user=ctx.os_user[:64]).to_dict()
    try:
        daemon.records.append("tool.connected", actor=actor, attrs=attrs)
    except Exception as exc:
        raise ApiError("recorder_unavailable", "the record could not be written") from exc


def _presence(daemon: Daemon, ctx: Context, summary: str, facts: dict[str, Any]) -> None:
    daemon.runs.presence.require(
        action=ACTION,
        target=f"{ACTION}:{facts.get('what', '')}",
        summary=summary,
        facts=facts,
        client_kind=ctx.client_kind,
        peer_pid=ctx.peer.pid,
    )


# -- status ------------------------------------------------------------------------------


def _statusline_state(env: Env) -> str:
    try:
        current = read_json(settings_path(env)) or {}
    except ConnectorError:
        return "unreadable"
    value = current.get("statusLine")
    if value is None:
        return "not_set"
    return "installed" if is_ours(value) else "other"


def surfaces_status(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``surfaces.status``."""
    found = watcher(daemon)
    settings = found.settings() if found is not None else Settings()
    config = daemon.config
    tool = backend()
    return {
        "notify": settings.notify,
        "notify_lessons": settings.notify_lessons,
        "run_summary": settings.run_summary,
        "quiet_hours": settings.quiet_hours,
        "config_hand_edited": bool(config is not None and config.hand_edited),
        "notifier": tool[0].rsplit("/", 1)[-1] if tool else None,
        "statusline": _statusline_state(build_env(daemon, {})),
    }


# -- configure ---------------------------------------------------------------------------


def _changes(params: Mapping[str, Any]) -> dict[str, Any]:
    changes: dict[str, Any] = {}
    for key in ("notify", "notify_lessons", "run_summary"):
        if key in params:
            if not isinstance(params[key], bool):
                raise ApiError("invalid_params", f"{key} must be true or false", field=key)
            changes[key] = params[key]
    if "quiet_hours" in params:
        value = params["quiet_hours"]
        if value is not None and (not isinstance(value, str) or not QUIET_HOURS.match(value)):
            raise ApiError(
                "invalid_params", "quiet_hours must look like 22:00-07:00", field="quiet_hours"
            )
        changes["quiet_hours"] = value
    if not changes:
        raise ApiError("invalid_params", "nothing to change", field="notify")
    return changes


def surfaces_configure(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``surfaces.configure``: write ``[surfaces]`` after presence."""
    changes = _changes(params)
    config = daemon.config
    if config is not None and config.hand_edited:
        raise ApiError(
            "invalid_params",
            "config.toml was changed outside KrewKal; confirm or restore it before changing "
            "notification settings",
        )
    data: dict[str, Any] = json.loads(
        json.dumps(config.data if config is not None else EMPTY_CONFIG)
    )
    table = dict(data.get("surfaces") or {})
    for key, value in changes.items():
        if value is None:
            table.pop(key, None)
        else:
            table[key] = value
    data["surfaces"] = table
    words = ", ".join(f"{k} = {v}" for k, v in sorted(changes.items()))
    _presence(
        daemon,
        ctx,
        f"Change KrewKal notification settings: {words}",
        {"what": "notify", "changes": changes},
    )
    from krewkal.judge.handlers import dump_toml  # noqa: PLC0415

    try:
        sha = write_config(daemon.home.config, dump_toml(data))
    except Exception as exc:
        raise ApiError("invalid_params", f"the config would not be valid: {exc}") from exc
    daemon.store.meta_set(META_CONFIG_SHA, sha)
    daemon.config = load_config(daemon.home.config, sha)
    _record(daemon, ctx, "notify_settings", [str(daemon.home.config)])
    settings = Settings.from_config(daemon.config.data)
    return {
        "notify": settings.notify,
        "notify_lessons": settings.notify_lessons,
        "run_summary": settings.run_summary,
        "quiet_hours": settings.quiet_hours,
        "config_sha256": sha,
    }


# -- status line -------------------------------------------------------------------------


def _install(daemon: Daemon, ctx: Context, env: Env, *, dry_run: bool) -> dict[str, Any]:
    path = settings_path(env)
    entry = statusline_entry(env)
    base = {"path": str(path), "snippet": _snippet(entry), "changed": False}
    try:
        existing = (read_json(path) or {}).get("statusLine")
    except ConnectorError as exc:
        raise ApiError("invalid_params", str(exc)) from exc
    if existing is not None and not is_ours(existing):
        return {**base, "status": "other_statusline"}
    if existing == entry:
        return {**base, "status": "installed"}
    if dry_run:
        return {**base, "status": "would_install"}
    _presence(
        daemon,
        ctx,
        f"Let KrewKal show its status line in Claude Code (adds statusLine to {path})",
        {"what": "statusline_install", "path": str(path), "command": entry["command"]},
    )

    def edit(current: dict[str, Any]) -> dict[str, Any]:
        found = current.get("statusLine")
        if found is not None and not is_ours(found):
            raise ConnectorError("someone set a statusLine during the prompt; nothing changed")
        current["statusLine"] = entry
        return current

    try:
        change = apply_json(env, "claude_code", path, edit, dry_run=False)
    except ConnectorError as exc:
        raise ApiError("invalid_params", str(exc)) from exc
    files = [change.path] if change is not None else []
    _record(daemon, ctx, "statusline_install", files)
    return {**base, "status": "installed", "changed": change is not None}


def _remove(daemon: Daemon, ctx: Context, env: Env, *, dry_run: bool) -> dict[str, Any]:
    path = settings_path(env)
    base = {"path": str(path), "snippet": "", "changed": False}
    try:
        existing = (read_json(path) or {}).get("statusLine")
    except ConnectorError as exc:
        raise ApiError("invalid_params", str(exc)) from exc
    if not is_ours(existing):
        return {**base, "status": "other_statusline" if existing is not None else "not_set"}
    if dry_run:
        return {**base, "status": "would_remove"}
    _presence(
        daemon,
        ctx,
        f"Remove KrewKal's status line from Claude Code ({path})",
        {"what": "statusline_remove", "path": str(path)},
    )

    def edit(current: dict[str, Any]) -> dict[str, Any]:
        if is_ours(current.get("statusLine")):
            current.pop("statusLine", None)
        return current

    try:
        change = apply_json(env, "claude_code", path, edit, dry_run=False)
    except ConnectorError as exc:
        raise ApiError("invalid_params", str(exc)) from exc
    _record(daemon, ctx, "statusline_remove", [change.path] if change is not None else [])
    return {**base, "status": "not_set", "changed": change is not None}


def surfaces_statusline(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``surfaces.statusline``: ``{action: install|remove, dry_run}``."""
    action = params.get("action", "install")
    if action not in ("install", "remove"):
        raise ApiError("invalid_params", "action must be install or remove", field="action")
    dry_run = params.get("dry_run") is True
    env = build_env(daemon, {})
    if action == "install":
        return _install(daemon, ctx, env, dry_run=dry_run)
    return _remove(daemon, ctx, env, dry_run=dry_run)


# -- test notification -------------------------------------------------------------------


def surfaces_notify_test(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``surfaces.notify_test``: one test notification, when notifications are on."""
    found = watcher(daemon)
    settings = found.settings() if found is not None else Settings()
    if not settings.notify:
        return {"shown": False, "reason": "notifications are off; turn them on first"}
    sender = found.notifier.sender if found is not None else system_sender
    if sender is system_sender and backend() is None:
        return {"shown": False, "reason": "no notification tool found on this machine"}
    shown = sender("KrewKal: test notification", "Notifications from KrewKal work.")
    return {"shown": bool(shown), "reason": None if shown else "the notification tool failed"}


SURFACE_HANDLERS: Mapping[str, Handler] = {
    "surfaces.status": surfaces_status,
    "surfaces.configure": surfaces_configure,
    "surfaces.statusline": surfaces_statusline,
    "surfaces.notify_test": surfaces_notify_test,
}

#: (method, who) rows for the daemon's method table (local-api.md section 3).
SURFACE_METHODS: tuple[tuple[str, str], ...] = (
    ("surfaces.status", "cli,console"),
    ("surfaces.configure", "cli"),
    ("surfaces.statusline", "cli"),
    ("surfaces.notify_test", "cli"),
)
