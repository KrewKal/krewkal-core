"""Fixtures for the presence, shim, engine, daemon and CLI tests."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from tests.presence.presence_helpers import Env, temp_env


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Iterator[Env]:
    """A temp HOME and KREWKAL_HOME, with scripted presence set to ``ok``."""
    with temp_env() as world:
        monkeypatch.setenv("HOME", str(world.home))
        monkeypatch.setenv("KREWKAL_HOME", str(world.kk_home.root))
        monkeypatch.setenv("KREWKAL_TEST_PRESENCE", "ok")
        yield world
