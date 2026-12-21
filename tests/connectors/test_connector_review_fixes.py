"""Review fixes for connect, disconnect and uninstall on a person's real settings files.

Each test runs the real daemon methods (presence in guarded test mode) against a temporary
HOME. Nothing touches the person's real home or tool settings.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from krewkal.connectors import cursor, kiro_cli, state
from krewkal.connectors.common import Env, backup, is_ours
from krewkal.core.daemon import Daemon
from tests.presence.presence_helpers import Env as World
from tests.presence.presence_helpers import client, dispatch, make_daemon, serving, temp_env


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    with temp_env() as env:
        monkeypatch.setenv("HOME", str(env.home))
        monkeypatch.setenv("KREWKAL_HOME", str(env.kk_home.root))
        monkeypatch.setenv("KREWKAL_TEST_PRESENCE", "ok")
        yield env


@pytest.fixture
def daemon(world: World) -> Iterator[Daemon]:
    with serving(make_daemon(world)) as running:
        yield running


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _call(daemon: Daemon, method: str, **params: Any) -> Any:
    return dispatch(daemon, method, {**params, "client": client()})


def test_reconnecting_kiro_keeps_the_persons_default_agent(daemon: Daemon, world: World) -> None:
    """Before the fix, a second ``connect kiro`` (or ``init`` again) replaced the state
    entry with one that had no previous default agent, so ``disconnect`` deleted the
    person's ``chat.defaultAgent`` instead of restoring it."""
    settings = world.home / ".kiro" / "settings" / "cli.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"chat.defaultAgent": "my-agent"}))
    _call(daemon, "connector.connect", tools=["kiro"])
    _call(daemon, "connector.connect", tools=["kiro"])
    assert _read(settings) == {"chat.defaultAgent": "krewkal"}
    _call(daemon, "connector.disconnect", tools=["kiro"])
    assert _read(settings) == {"chat.defaultAgent": "my-agent"}


def test_connecting_a_tool_at_a_second_scope_is_refused(daemon: Daemon, world: World) -> None:
    """Before the fix, connecting Cursor at project scope after user scope replaced the
    state entry, and uninstall then left the user-scope fail-closed hooks in
    ~/.cursor/hooks.json, pointing at a KrewKal that was gone."""
    _call(daemon, "connector.connect", tools=["cursor"])
    user_hooks = world.home / ".cursor" / "hooks.json"
    assert any(is_ours(h["command"]) for h in _read(user_hooks)["hooks"]["preToolUse"])
    result = _call(
        daemon,
        "connector.connect",
        tools=["cursor"],
        scope="project",
        workspace=str(world.workspace),
    )
    [item] = result["results"]
    assert item["ok"] is False
    assert "already connected at user scope" in item["error"]
    assert not (world.workspace / ".cursor" / "hooks.json").exists()
    assert state.load(world.kk_home.root)["cursor"]["scope"] == "user"
    _call(daemon, "connector.disconnect", tools=["cursor"])
    assert not user_hooks.exists()


def _env(world: World) -> Env:
    return Env(
        user_home=world.home,
        kk_home=world.kk_home.root,
        python="/usr/bin/python3",
        workspace=world.workspace,
    )


def test_a_second_backup_in_the_same_second_keeps_the_first(world: World) -> None:
    env = _env(world)
    path = world.home / "settings.json"
    path.write_text('{"original": true}\n')
    first = backup(env, "cursor", path)
    path.write_text('{"changed": true}\n')
    second = backup(env, "cursor", path)
    assert first is not None
    assert second is not None
    assert first != second
    assert _read(first) == {"original": True}


def test_connect_then_disconnect_keeps_the_original_in_the_backups(world: World) -> None:
    env = _env(world)
    path = cursor.hooks_path(env)
    path.parent.mkdir(parents=True)
    original = {"version": 1, "hooks": {"stop": [{"command": "./notify.sh"}]}}
    path.write_text(json.dumps(original))
    cursor.connect(env, scope="user", dry_run=False)
    cursor.disconnect(env, {"scope": "user"}, dry_run=False)
    copies = [_read(p) for p in (env.kk_home / "connectors" / "backups" / "cursor").iterdir()]
    assert original in copies


def test_symlinked_settings_file_stays_a_link(world: World) -> None:
    """Before the fix, a settings file linked from a dotfiles repo was replaced by a plain
    file: the repo copy never got the change and the link was lost."""
    env = _env(world)
    dotfiles = world.home / "dotfiles" / "kiro-cli.json"
    dotfiles.parent.mkdir(parents=True)
    dotfiles.write_text(json.dumps({"chat.defaultAgent": "mine"}))
    link = kiro_cli.settings_path(env)
    link.parent.mkdir(parents=True)
    os.symlink(dotfiles, link)
    _, extra = kiro_cli.connect(env, scope="user", dry_run=False)
    assert link.is_symlink()
    assert _read(dotfiles)["chat.defaultAgent"] == "krewkal"
    kiro_cli.disconnect(env, {"scope": "user", **extra}, dry_run=False)
    assert link.is_symlink()
    assert _read(dotfiles) == {"chat.defaultAgent": "mine"}
