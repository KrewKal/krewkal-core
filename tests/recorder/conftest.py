"""Shared fixtures for recorder tests.

Every test runs with a temporary HOME and KREWKAL_HOME, keeps signing keys in a file
store under the temporary directory, and uses a clock the test controls.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from krewkal.recorder import AnchorConfig, FileKeyStore, GitAnchor, Recorder
from tests.recorder.recorder_helpers import GIT, Clock


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_home = tmp_path / "user-home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("KREWKAL_HOME", str(tmp_path / "kk-home"))


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / "kk-home"


@pytest.fixture
def store(tmp_path: Path) -> FileKeyStore:
    return FileKeyStore(tmp_path / "secrets")


@pytest.fixture
def bare_remote(tmp_path: Path) -> Path:
    remote = tmp_path / "anchors.git"
    subprocess.run([GIT, "init", "--quiet", "--bare", str(remote)], check=True)
    return remote


@pytest.fixture
def make_anchor(tmp_path: Path, bare_remote: Path) -> Callable[[], GitAnchor]:
    def factory() -> GitAnchor:
        config = AnchorConfig(remote=str(bare_remote), branch="anchors/host-01")
        return GitAnchor(config, tmp_path / "kk-home" / "recorder" / "anchor-repo")

    return factory


@pytest.fixture
def recorder(home: Path, store: FileKeyStore, clock: Clock) -> Iterator[Recorder]:
    rec = Recorder.create(home, store, pid=4242, clock=clock)
    yield rec
    rec.close()
