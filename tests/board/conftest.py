"""Fixtures for the board, inbox, lesson and MCP tests.

Every test runs a real core daemon on both sockets in a short temporary directory, with
a temporary HOME and KREWKAL_HOME, in-memory records and secrets, and guarded test-mode
presence. Nothing touches the person's real home, tool settings or keychain.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from krewkal.core.daemon import Daemon
from tests.board.board_helpers import Board
from tests.presence.presence_helpers import Env, make_daemon, serving, temp_env


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Iterator[Env]:
    """A temp HOME and KREWKAL_HOME, with scripted presence set to ``ok``."""
    with temp_env() as world:
        monkeypatch.setenv("HOME", str(world.home))
        monkeypatch.setenv("KREWKAL_HOME", str(world.kk_home.root))
        monkeypatch.setenv("KREWKAL_TEST_PRESENCE", "ok")
        yield world


@pytest.fixture
def daemon(env: Env) -> Iterator[Daemon]:
    with serving(make_daemon(env), env.workspace) as running:
        yield running


@pytest.fixture
def board(daemon: Daemon, env: Env) -> Board:
    return Board(daemon, env)
