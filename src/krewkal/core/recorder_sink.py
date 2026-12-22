"""The daemon's link to the flight recorder (docs/contracts/recorder.md, ADR 0012).

- :class:`KeychainKeyStore` lets the recorder keep its signing key in the same place as
  the daemon's other secrets (:mod:`krewkal.core.keychain`): the OS keychain, or the
  0600 file fallback only after ``--insecure-file-keys``. There is one key-store decision
  per home, not two.
- :class:`RecorderSink` is the :class:`~krewkal.core.seams.RecordSink` the daemon writes
  to. It appends to the hash chain and writes a signed checkpoint after every run state
  change and incident, so the latest state is always signed.
- :func:`open_recorder` creates the chain on the daemon's first start and opens it on
  every later start.

Any append failure raises :class:`~krewkal.recorder.RecorderUnavailableError`; the run
manager maps it to the local API error ``recorder_unavailable`` and refuses the action
when the record is required.
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable, Mapping
from typing import Any

from krewkal.core.keychain import Keychain
from krewkal.core.paths import KrewkalHome
from krewkal.recorder import Recorder, RecorderPaths

#: Record types after which the chain head is signed at once.
STATE_CHANGE_TYPES = frozenset(
    {"run.started", "run.state_changed", "policy.applied", "trial.started", "trial.ended"}
)
INCIDENT_TYPES = frozenset({"incident"})


class KeychainKeyStore:
    """The recorder's :class:`~krewkal.recorder.KeyStore` on top of core's keychain.

    Recorder account names contain characters the keychain does not accept in a key name,
    so each is mapped to ``recorder.<sha256 prefix>``, which is stable and one-to-one for
    practical purposes.
    """

    def __init__(self, keychain: Keychain) -> None:
        self.keychain = keychain
        self.fallback = keychain.kind == "file"

    @staticmethod
    def _name(account: str) -> str:
        return "recorder." + hashlib.sha256(account.encode("ascii")).hexdigest()[:40]

    def get(self, account: str) -> bytes | None:
        """The secret for ``account``, or None."""
        return self.keychain.get(self._name(account))

    def put(self, account: str, secret: bytes) -> None:
        """Store or replace the secret for ``account``."""
        self.keychain.set(self._name(account), secret)

    def delete(self, account: str) -> None:
        """Remove the secret for ``account``."""
        self.keychain.delete(self._name(account))


class RecorderSink:
    """Writes the daemon's records to the hash chain. Thread-safe."""

    def __init__(self, recorder: Recorder) -> None:
        self.recorder = recorder
        self._lock = threading.Lock()
        #: Called with each record after it is written, outside the lock (the daemon's
        #: surfaces watcher). It must not raise.
        self.observer: Callable[[object], None] | None = None

    def append(
        self,
        record_type: str,
        /,
        *,
        actor: Mapping[str, str],
        attrs: Mapping[str, Any] | None = None,
        run_id: str | None = None,
    ) -> object:
        """Append one record; sign the head after state changes and incidents."""
        with self._lock:
            record = self.recorder.append(record_type, actor=actor, attrs=attrs, run_id=run_id)
            if record_type in STATE_CHANGE_TYPES:
                self.recorder.checkpoint("state_change")
            elif record_type in INCIDENT_TYPES:
                self.recorder.checkpoint("incident")
        if self.observer is not None:
            self.observer(record)
        return record

    def head_seq(self) -> int:
        """Sequence number of the last record."""
        return self.recorder.head_seq

    def tick(self, *, run_active: bool) -> None:
        """Interval checkpoints and anchor scheduling."""
        with self._lock:
            self.recorder.tick(run_active=run_active)

    def close(self) -> None:
        """Write ``daemon.stopped``, sign it with a ``shutdown`` checkpoint, release the chain."""
        with self._lock:
            self.recorder.close()


def open_recorder(home: KrewkalHome, keychain: Keychain, *, pid: int | None) -> Recorder:
    """Open the chain under ``home``, creating it (and its signing key) on first start.

    Either way the recorder itself writes ``daemon.started`` with the daemon's pid.
    """
    store = KeychainKeyStore(keychain)
    if RecorderPaths(home.root).chain_id.exists():
        return Recorder.open(home.root, store, pid=pid)
    return Recorder.create(home.root, store, pid=pid)
