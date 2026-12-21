"""Shared fixtures for core tests.

Every test runs with a temporary ``HOME`` and ``KREWKAL_HOME`` and with the ``keyring``
null backend, so no test reads or writes the real home directory or the real OS
keychain. The one test that uses the OS keychain opts in explicitly (see
``test_core_keychain_identity.py``) and uses a KrewKal test service name.
"""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from krewkal.core.keychain import Keychain
from krewkal.core.paths import KrewkalHome
from krewkal.core.presence_gate import PresenceGate
from krewkal.core.runs import RunManager
from krewkal.core.seams import MemoryRecordSink
from krewkal.core.store import Store, open_store
from krewkal.core.task_loader import DefaultTaskLoader
from tests.core.core_helpers import (
    MemorySecrets,
    ScriptedPresence,
    StepClock,
    approve_policy,
    write_task,
)


@pytest.fixture(autouse=True)
def _isolated_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    user_home = tmp_path / "home"
    user_home.mkdir()
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")
    short = Path(tempfile.mkdtemp(prefix="kk", dir="/tmp"))
    monkeypatch.setenv("KREWKAL_HOME", str(short / "kh"))
    yield
    shutil.rmtree(short, ignore_errors=True)


@pytest.fixture
def home() -> KrewkalHome:
    h = KrewkalHome.resolve()
    h.ensure()
    return h


@pytest.fixture
def secrets_backend() -> MemorySecrets:
    return MemorySecrets()


@pytest.fixture
def keychain(home: KrewkalHome, secrets_backend: MemorySecrets) -> Keychain:
    return Keychain(secrets_backend, "test")


@pytest.fixture
def store(home: KrewkalHome, keychain: Keychain) -> Iterator[Store]:
    s = open_store(home.store_db, keychain)
    yield s
    s.close()


@pytest.fixture
def clock() -> StepClock:
    return StepClock()


@pytest.fixture
def records() -> MemoryRecordSink:
    return MemoryRecordSink()


@pytest.fixture
def presence() -> ScriptedPresence:
    return ScriptedPresence()


@pytest.fixture
def manager(
    home: KrewkalHome,
    store: Store,
    clock: StepClock,
    records: MemoryRecordSink,
    presence: ScriptedPresence,
) -> RunManager:
    gate = PresenceGate(presence, records, clock, lambda: "tester")
    return RunManager(
        home=home,
        store=store,
        clock=clock,
        records=records,
        presence=gate,
        task_loader=DefaultTaskLoader(),
    )


@pytest.fixture
def workspace(tmp_path: Path, store: Store) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    write_task(ws)
    approve_policy(store, ws)
    return ws
