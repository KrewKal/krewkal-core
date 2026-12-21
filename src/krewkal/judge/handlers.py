"""Local API handlers for judges and the decider (local-api.md section 3, judge.md).

Presence-gated: ``judge.add``, ``judge.remove``, ``judge.set_key``, ``judge.allowed_hosts`` and
``judge.decider_install``. The daemon writes ``config.toml`` itself, keeps its hash and
records it in a ``tool.connected`` record (``krewkal.judge.config_sha256``).
``judge.decider_install`` runs in the background; ``judge.decider_status`` reports progress
and, when done, the model and lock hash.
"""

from __future__ import annotations

import json
import os
import platform
import re
import threading
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast

from krewkal.core.config import EMPTY_CONFIG, load_config, write_config
from krewkal.core.errors import ApiError
from krewkal.core.seams import Actor
from krewkal.integrations.decider.install import (
    DEFAULT_MODEL,
    DeciderError,
    DeciderPaths,
    check_platform,
    install,
    memory_bytes,
)
from krewkal.integrations.decider.serve import DeciderServer
from krewkal.judge.keys import KeyStore, OsKeyStore, parse_key_ref
from krewkal.judge.prompt import PostInput
from krewkal.judge.service import JudgeService
from krewkal.judge.verdict import JudgeError

if TYPE_CHECKING:
    from krewkal.core.daemon import Context, Daemon

META_CONFIG_SHA = "config_sha256"
NAME = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
TEST_POST = PostInput(
    kind="status",
    subject="Validator done",
    body="Added validate_email() with tests for empty, missing @ and unicode input. All pass.",
    task_text="Write an email validator function with tests.",
)


class JudgeState:
    """Per-daemon judge objects, created on first use."""

    def __init__(self, daemon: Daemon, keys: KeyStore | None = None) -> None:
        self.keys: KeyStore = keys or OsKeyStore()
        self.decider = DeciderServer(DeciderPaths.for_home(daemon.home), environ=os.environ)
        self.install_status: dict[str, Any] = {"state": "idle"}
        self.lock = threading.Lock()
        self.service = self._build(daemon)

    def _build(self, daemon: Daemon) -> JudgeService:
        config = daemon.config
        return JudgeService(
            config.data if config is not None else None,
            records=daemon.records,
            keys=self.keys,
            decider_url=self.decider.url,
            enabled=config is not None and config.judges_enabled,
        )

    def close(self) -> None:
        """Daemon shutdown: stop the decider."""
        self.decider.stop()

    def reload(self, daemon: Daemon) -> None:
        """Rebuild the service after the config changed."""
        self.service = self._build(daemon)


def state(daemon: Daemon) -> JudgeState:
    """The daemon's judge state."""
    existing = daemon.integrations.get("judge")
    if isinstance(existing, JudgeState):
        return existing
    created = JudgeState(daemon, cast("KeyStore | None", daemon.integrations.get("judge_keys")))
    daemon.integrations["judge"] = created
    return created


def _name(params: Mapping[str, Any]) -> str:
    name = params.get("name")
    if not isinstance(name, str) or not NAME.match(name):
        raise ApiError("invalid_params", "name must match ^[a-z][a-z0-9_-]{0,31}$", field="name")
    return name


def _current(daemon: Daemon) -> dict[str, Any]:
    if daemon.config is not None and not daemon.config.hand_edited:
        copied: dict[str, Any] = json.loads(json.dumps(daemon.config.data))
        return copied
    return dict(EMPTY_CONFIG)


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=True)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    raise ApiError("invalid_params", "unsupported config value")


def _toml_key(key: str) -> str:
    return key if re.match(r"^[A-Za-z0-9_-]+$", key) else json.dumps(key, ensure_ascii=True)


def dump_toml(data: Mapping[str, Any], prefix: str = "") -> str:
    """TOML for the config's shapes (tables of scalars and lists). Deterministic."""
    lines: list[str] = []
    tables: list[tuple[str, Mapping[str, Any]]] = []
    for key in sorted(data):
        value = data[key]
        if isinstance(value, Mapping):
            tables.append((key, value))
        else:
            lines.append(f"{_toml_key(key)} = {_toml_value(value)}")
    out = "\n".join(lines)
    for key, table in tables:
        name = f"{prefix}.{_toml_key(key)}" if prefix else _toml_key(key)
        body = dump_toml(table, name)
        scalars = [k for k in table if not isinstance(table[k], Mapping)]
        header = f"[{name}]\n" if scalars or not table else ""
        out += ("\n\n" if out else "") + header + body
    return out.strip("\n") + ("\n" if not prefix else "")


def _save(daemon: Daemon, data: dict[str, Any], ctx: Context) -> str:
    try:
        sha = write_config(daemon.home.config, dump_toml(data))
    except Exception as exc:
        raise ApiError("invalid_params", f"the config would not be valid: {exc}") from exc
    daemon.store.meta_set(META_CONFIG_SHA, sha)
    daemon.config = load_config(daemon.home.config, sha)
    daemon.records.append(
        "tool.connected",
        actor=Actor(kind="person", os_user=ctx.os_user[:64]).to_dict(),
        attrs={"krewkal.judge.config_sha256": sha},
    )
    state(daemon).reload(daemon)
    return sha


def _presence(  # noqa: PLR0913, PLR0917 - one prompt, its parts
    daemon: Daemon, ctx: Context, action: str, target: str, summary: str, facts: dict[str, Any]
) -> None:
    daemon.runs.presence.require(
        action=action,
        target=target,
        summary=summary,
        facts=facts,
        client_kind=ctx.client_kind,
        peer_pid=ctx.peer.pid,
    )


def judge_status(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``judge.status``."""
    st = state(daemon)
    return {
        "enabled": st.service.enabled,
        "profiles": st.service.status(),
        "decider": st.decider.status(),
    }


def judge_add(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``judge.add``: add or replace a profile (presence)."""
    name = _name(params)
    profile = params.get("profile")
    if not isinstance(profile, dict):
        raise ApiError("invalid_params", "profile must be an object", field="profile")
    if "key_ref" in profile:
        try:
            parse_key_ref(str(profile["key_ref"]))
        except JudgeError as exc:
            raise ApiError("invalid_params", str(exc), field="profile.key_ref") from exc
    data = _current(daemon)
    data.setdefault("judge", {}).setdefault("profiles", {})[name] = profile
    shown = ", ".join(f"{k}={v}" for k, v in sorted(profile.items()))
    _presence(
        daemon,
        ctx,
        "judge_change",
        name,
        f"Add judge profile {name}: {shown}",
        {"profile": profile},
    )
    return {"name": name, "config_sha256": _save(daemon, data, ctx)}


def judge_remove(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``judge.remove`` (presence)."""
    name = _name(params)
    data = _current(daemon)
    profiles = data.get("judge", {}).get("profiles", {})
    if name not in profiles:
        raise ApiError("invalid_params", "no such judge profile")
    _presence(daemon, ctx, "judge_change", name, f"Remove judge profile {name}", {})
    del profiles[name]
    return {"name": name, "config_sha256": _save(daemon, data, ctx)}


def judge_set_key(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``judge.set_key``: store the profile's key in the OS keychain (presence)."""
    name = _name(params)
    key = params.get("key")
    if not isinstance(key, str) or not 8 <= len(key) <= 4096 or not key.isprintable():
        raise ApiError("invalid_params", "key must be 8 to 4096 printable characters")
    profile = (_current(daemon).get("judge", {}).get("profiles", {})).get(name)
    if not isinstance(profile, dict) or "key_ref" not in profile:
        raise ApiError("invalid_params", "the profile has no key_ref")
    try:
        service, account = parse_key_ref(str(profile["key_ref"]))
    except JudgeError as exc:
        raise ApiError("invalid_params", str(exc), field="key_ref") from exc
    _presence(
        daemon,
        ctx,
        "judge_change",
        name,
        f"Store the key for judge profile {name}",
        {"key_ref": profile["key_ref"]},
    )
    try:
        state(daemon).keys.set(service, account, key)
    except JudgeError as exc:
        raise ApiError("invalid_params", exc.code) from exc
    sha = daemon.config.sha256 if daemon.config is not None else None
    return {"name": name, "config_sha256": sha}


def judge_allowed_hosts(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``judge.allowed_hosts``: add or remove extra openai_compatible hosts (presence)."""
    add = [str(h) for h in params.get("add") or []]
    remove = {str(h) for h in params.get("remove") or []}
    data = _current(daemon)
    judge = data.setdefault("judge", {})
    hosts = [h for h in judge.get("allowed_hosts", []) if h not in remove]
    hosts += [h for h in add if h not in hosts]
    _presence(
        daemon,
        ctx,
        "judge_change",
        "hosts",
        "Judge hosts: " + ", ".join(hosts),
        {"hosts": hosts},
    )
    judge["allowed_hosts"] = hosts
    _save(daemon, data, ctx)
    return {"allowed_hosts": hosts}


def judge_test(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``judge.test``: one benign test post through the profile."""
    name = _name(params)
    outcome = state(daemon).service.review(name, TEST_POST)
    out: dict[str, Any] = {"ok": outcome.verdict is not None, "latency_ms": outcome.latency_ms}
    if outcome.error:
        out["error"] = outcome.error
    if outcome.verdict:
        out["verdict"] = outcome.verdict.to_json()
    return out


def decider_install(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``judge.decider_install`` (presence, licence accepted in the CLI): background install."""
    model = params.get("model") or DEFAULT_MODEL
    if params.get("licence_accepted") is not True:
        raise ApiError("invalid_params", "the licence must be accepted (type accept in the CLI)")
    try:
        check_platform(platform.system(), platform.machine().lower(), memory_bytes())
    except DeciderError as exc:
        raise ApiError("invalid_params", exc.message, reason=exc.code) from exc
    st = state(daemon)
    with st.lock:
        if st.install_status.get("state") == "installing":
            return dict(st.install_status)
    _presence(
        daemon,
        ctx,
        "decider_install",
        str(model),
        f"Install the local decider {model} (about 14 GB)",
        {"model": model},
    )
    paths = DeciderPaths.for_home(daemon.home)

    def progress(text: str) -> None:
        with st.lock:
            st.install_status = {"state": "installing", "model": model, "step": text}

    def work() -> None:
        try:
            result = install(paths, str(model), environ=os.environ, progress=progress)
            daemon.records.append(
                "tool.connected",
                actor=Actor(kind="person", os_user=ctx.os_user[:64]).to_dict(),
                attrs={"krewkal.judge.decider_lock_sha256": result["lock_sha256"]},
            )
            with st.lock:
                st.install_status = {"state": "installed", **result}
        except DeciderError as exc:
            with st.lock:
                st.install_status = {"state": "error", "model": model, "error": exc.message}

    progress("starting")
    threading.Thread(target=work, name="decider-install", daemon=True).start()
    return dict(st.install_status)


def decider_serve(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``judge.decider_serve``."""
    try:
        return state(daemon).decider.start()
    except DeciderError as exc:
        return {"state": "error", "error": exc.code}


def decider_stop(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``judge.decider_stop``."""
    return state(daemon).decider.stop()


def decider_status(daemon: Daemon, params: dict[str, Any], ctx: Context) -> Any:
    """``judge.decider_status``: the server and the last install."""
    st = state(daemon)
    with st.lock:
        install_status = dict(st.install_status)
    return {**st.decider.status(), "install": install_status}


JUDGE_HANDLERS = {
    "judge.status": judge_status,
    "judge.add": judge_add,
    "judge.remove": judge_remove,
    "judge.set_key": judge_set_key,
    "judge.allowed_hosts": judge_allowed_hosts,
    "judge.test": judge_test,
    "judge.decider_install": decider_install,
    "judge.decider_serve": decider_serve,
    "judge.decider_stop": decider_stop,
    "judge.decider_status": decider_status,
}
