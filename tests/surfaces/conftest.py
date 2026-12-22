"""Every surfaces test runs with a temporary ``HOME`` and ``KREWKAL_HOME``.

So no test reads or writes the real KrewKal home, the real Claude Code settings or the
real OS keychain.
"""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolated_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    user_home = tmp_path / "home"
    user_home.mkdir()
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    short = Path(tempfile.mkdtemp(prefix="kk", dir="/tmp"))
    monkeypatch.setenv("KREWKAL_HOME", str(short / "kh"))
    yield
    shutil.rmtree(short, ignore_errors=True)
