"""The flight recorder the daemon writes to: append, checkpoint, rotate, anchor.

One :class:`Recorder` owns one chain under ``$KREWKAL_HOME/recorder/`` and holds an
exclusive lock on it while open. Every method that writes is thread-safe.

Typical daemon use::

    rec = Recorder.open(home, pid=os.getpid())      # or Recorder.create(...) at init
    rec.append("decision", actor=..., attrs={...}, run_id=run_id)
    rec.checkpoint("state_change")
    rec.tick(run_active=True)                        # every few seconds
    rec.push_anchors()                               # from a worker thread
    rec.close()                                      # daemon.stopped and a shutdown checkpoint

Any failure to append raises :class:`RecorderUnavailableError`; the daemon maps it to
``recorder_unavailable`` and denies the call it was recording (decision.md section 7).
"""

from __future__ import annotations

import fcntl
import os
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

from krewkal.recorder.anchor import AnchorError, GitAnchor
from krewkal.recorder.bundle import ChainSlice, ExportInputs, build_bundle
from krewkal.recorder.canonical import ZERO_HASH, canonical, sha256_bytes
from krewkal.recorder.files import RecorderPaths, append_line, parse_line, read_lines, write_once
from krewkal.recorder.hashing import (
    checkpoint_hash,
    checkpoint_signing_input,
    record_hash,
)
from krewkal.recorder.ids import format_ts, new_id, parse_ts
from krewkal.recorder.keys import (
    KeyStore,
    SigningKey,
    default_keystore,
    make_key_entry,
    resolve_key_path,
)
from krewkal.recorder.scrub import ScrubPreset
from krewkal.recorder.validate import (
    CHECKPOINT_REASONS,
    RecorderUnavailableError,
    RecordRejectedError,
    checkpoint_errors,
    require_valid_record,
)

__all__ = [
    "ANCHOR_REASONS",
    "AnchorPushResult",
    "ExportResult",
    "Recorder",
    "checkpoint_hash",
    "record_hash",
    "signing_account",
]

COUNT_INTERVAL: Final = 256
TIME_INTERVAL: Final = timedelta(seconds=60)
ANCHOR_INTERVAL: Final = timedelta(minutes=15)
ANCHOR_REASONS: Final = frozenset({"state_change", "incident", "export", "rotation"})
BACKOFF_START: Final = timedelta(seconds=30)
BACKOFF_MAX: Final = timedelta(minutes=15)
DAEMON: Final[Mapping[str, str]] = {"kind": "daemon"}


def signing_account(chain_id: str, key_id: str) -> str:
    """Key store account name for one signing key."""
    return f"recorder-signing.{chain_id}.{key_id.replace(':', '-')}"


@dataclass(frozen=True)
class AnchorPushResult:
    """Outcome of one anchor push attempt."""

    ok: bool
    commit: str | None
    seqs: tuple[int, ...]
    error: str | None = None


@dataclass(frozen=True)
class ExportResult:
    """Outcome of :meth:`Recorder.export` (local API ``recorder.export``)."""

    bundle_id: str
    path: Path
    manifest_sha256: str
    from_seq: int
    to_seq: int


class Recorder:
    """Writer for one hash chain. Construct with :meth:`create` or :meth:`open`."""

    def __init__(
        self,
        paths: RecorderPaths,
        keystore: KeyStore,
        clock: Callable[[], datetime],
        anchor: GitAnchor | None,
    ) -> None:
        self.paths = paths
        self.keystore = keystore
        self.anchor = anchor
        self._clock = clock
        self._lock = threading.RLock()
        self._lock_fd: int | None = None
        self.chain_id = ""
        self._key: SigningKey | None = None
        self.head_seq = -1
        self.head_hash = ZERO_HASH
        self._last_cp: dict[str, Any] | None = None
        self._last_cp_time: datetime | None = None
        self._since_cp = 0
        self._last_anchor_seq = -1
        self._last_anchor_time: datetime | None = None
        self._anchor_due: set[int] = set()
        self._next_anchor_try: datetime | None = None
        self._backoff = BACKOFF_START
        self.warnings: list[str] = []
        self.closed = False

    # ----- construction -------------------------------------------------------------

    @classmethod
    def create(
        cls,
        home: Path,
        keystore: KeyStore | None = None,
        *,
        pid: int | None = None,
        clock: Callable[[], datetime] | None = None,
        anchor: GitAnchor | None = None,
    ) -> Recorder:
        """Create a new chain and signing key, write ``daemon.started`` and a checkpoint.

        Refused if a chain already exists under ``home``.
        """
        paths = RecorderPaths(home)
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        paths.directory.mkdir(mode=0o700, exist_ok=True)
        os.chmod(paths.directory, 0o700)
        if paths.chain_id.exists():
            raise RecorderUnavailableError("a chain already exists here")
        store = keystore if keystore is not None else default_keystore(home)
        rec = cls(paths, store, clock or _utc_now, anchor)
        rec._acquire()
        try:
            now = rec._now()
            chain_id = new_id("chn", now)
            key = SigningKey.generate()
            store.put(signing_account(chain_id, key.key_id), key.seed())
            append_line(paths.keys, make_key_entry(chain_id, key, key, format_ts(now)))
            write_once(paths.chain_id, chain_id.encode("ascii") + b"\n")
            rec.chain_id = chain_id
            rec._key = key
            rec._started(pid)
        except BaseException:
            rec._release()
            raise
        return rec

    @classmethod
    def open(
        cls,
        home: Path,
        keystore: KeyStore | None = None,
        *,
        pid: int | None = None,
        clock: Callable[[], datetime] | None = None,
        anchor: GitAnchor | None = None,
    ) -> Recorder:
        """Open an existing chain for writing and append ``daemon.started``."""
        paths = RecorderPaths(home)
        if not paths.chain_id.exists():
            raise RecorderUnavailableError("no chain here; create one first")
        store = keystore if keystore is not None else default_keystore(home)
        rec = cls(paths, store, clock or _utc_now, anchor)
        rec._acquire()
        try:
            rec._load()
            rec._started(pid)
        except BaseException:
            rec._release()
            raise
        return rec

    def _acquire(self) -> None:
        fd = os.open(self.paths.lock, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            raise RecorderUnavailableError("the chain is open in another process") from exc
        self._lock_fd = fd

    def _release(self) -> None:
        if self._lock_fd is not None:
            fcntl.flock(self._lock_fd, fcntl.LOCK_UN)
            os.close(self._lock_fd)
            self._lock_fd = None

    def _load(self) -> None:
        paths = self.paths
        self.chain_id = paths.chain_id.read_text(encoding="ascii").strip()
        entries = [parse_line(line) for line in read_lines(paths.keys)]
        path, errors = resolve_key_path(entries, self.chain_id)
        if errors or not path:
            raise RecorderUnavailableError(f"keys.jsonl does not verify: {errors}")
        current = path[-1]
        seed = self.keystore.get(signing_account(self.chain_id, current.key_id))
        if seed is None:
            raise RecorderUnavailableError(f"signing key {current.key_id} is not in the key store")
        key = SigningKey.from_seed(seed)
        if key.key_id != current.key_id:
            raise RecorderUnavailableError("the stored signing key does not match keys.jsonl")
        self._key = key
        data = paths.records.read_bytes() if paths.records.exists() else b""
        if data and not data.endswith(b"\n"):
            raise RecorderUnavailableError("records.jsonl ends with a partial line")
        lines = read_lines(paths.records)
        if lines:
            last = parse_line(lines[-1])
            if record_hash(last) != last.get("hash") or last.get("chain_id") != self.chain_id:
                raise RecorderUnavailableError("the last record does not verify")
            self.head_seq = int(last["seq"])
            self.head_hash = str(last["hash"])
        cps = read_lines(paths.checkpoints)
        if cps:
            self._last_cp = parse_line(cps[-1])
            self._last_cp_time = self._now()
            self._since_cp = self.head_seq - int(self._last_cp["seq"])
        anchors = read_lines(paths.anchors)
        if anchors:
            last_anchor = parse_line(anchors[-1])
            self._last_anchor_seq = int(last_anchor["checkpoint_seq"])
            self._last_anchor_time = parse_ts(str(last_anchor["ts"]))
        for line in cps:
            cp = parse_line(line)
            if cp.get("reason") in ANCHOR_REASONS and int(cp["seq"]) > self._last_anchor_seq:
                self._anchor_due.add(int(cp["seq"]))

    def _started(self, pid: int | None) -> None:
        if self.keystore.fallback:
            self.warnings.append(
                "the signing key is in a file, not the OS keychain; any process running as "
                "this user can read it"
            )
        attrs: dict[str, Any] = {
            "krewkal.recorder.key_store": "file" if self.keystore.fallback else "keychain"
        }
        if pid is not None:
            attrs["krewkal.daemon.pid"] = pid
        last = self._last_cp
        if last is not None and int(last["seq"]) == self.head_seq:
            # The recorder stopped between a checkpoint and its record. Complete the pair,
            # so verify can treat a chain that ends at a checkpoint as cut (ADR 0028).
            self.append(
                "checkpoint",
                attrs={
                    "krewkal.checkpoint.seq": last["seq"],
                    "krewkal.checkpoint.sha256": checkpoint_hash(last),
                },
            )
        self.append("daemon.started", attrs=attrs)
        if self.head_seq == 0:
            self.checkpoint("state_change")

    # ----- properties --------------------------------------------------------------------

    @property
    def key_id(self) -> str:
        """Id of the key that signs new checkpoints."""
        return self._signing_key().key_id

    @property
    def last_checkpoint(self) -> dict[str, Any] | None:
        """The most recent checkpoint written, if any."""
        return self._last_cp

    def _signing_key(self) -> SigningKey:
        if self._key is None:
            raise RecorderUnavailableError("the recorder has no signing key")
        return self._key

    def _now(self) -> datetime:
        moment = self._clock()
        if moment.tzinfo is None:
            raise RecorderUnavailableError("the recorder clock must be timezone-aware")
        return moment

    def _check_open(self) -> None:
        if self.closed or self._lock_fd is None:
            raise RecorderUnavailableError("the recorder is closed")

    # ----- writing ---------------------------------------------------------------------

    def append(
        self,
        record_type: str,
        /,
        *,
        actor: Mapping[str, str] = DAEMON,
        attrs: Mapping[str, Any] | None = None,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        """Validate, hash and append one record; return it.

        Raises :class:`RecordRejectedError` (a :class:`RecorderUnavailableError`) if the record
        breaks the schema or the content-free rule, and :class:`RecorderUnavailableError` if it
        cannot be written. May write a ``count`` or ``interval`` checkpoint afterwards.
        """
        with self._lock:
            self._check_open()
            now = self._now()
            record: dict[str, Any] = {
                "schema": "krewkal.record/1",
                "chain_id": self.chain_id,
                "seq": self.head_seq + 1,
                "record_id": new_id("rec", now),
                "ts": format_ts(now),
                "type": record_type,
                "actor": dict(actor),
                "attrs": dict(attrs or {}),
                "prev": self.head_hash,
            }
            if run_id is not None:
                record["run_id"] = run_id
            try:
                record["hash"] = record_hash(record)
            except (TypeError, ValueError) as exc:
                raise RecordRejectedError([f"record is not canonical JSON: {exc}"]) from exc
            require_valid_record(record)
            try:
                append_line(self.paths.records, record)
            except OSError as exc:
                raise RecorderUnavailableError(f"could not write the record: {exc}") from exc
            self.head_seq = record["seq"]
            self.head_hash = record["hash"]
            if record_type != "checkpoint":
                self._since_cp += 1
                self._maybe_checkpoint(now)
            return record

    def _maybe_checkpoint(self, now: datetime) -> None:
        if self._since_cp >= COUNT_INTERVAL:
            self.checkpoint("count")
        elif (
            self._since_cp > 0
            and self._last_cp_time is not None
            and now - self._last_cp_time >= TIME_INTERVAL
        ):
            self.checkpoint("interval")

    def checkpoint(self, reason: str) -> dict[str, Any]:
        """Sign the chain head, append the checkpoint and a ``checkpoint`` record.

        If the head is already signed, returns the last checkpoint unchanged.
        """
        if reason not in CHECKPOINT_REASONS:
            raise ValueError(f"unknown checkpoint reason {reason!r}")
        with self._lock:
            self._check_open()
            last = self._last_cp
            if last is not None and int(last["seq"]) == self.head_seq:
                return last
            if self.head_seq < 0:
                raise RecorderUnavailableError("there is no record to sign")
            now = self._now()
            key = self._signing_key()
            cp: dict[str, Any] = {
                "schema": "krewkal.checkpoint/1",
                "chain_id": self.chain_id,
                "seq": self.head_seq,
                "head_hash": self.head_hash,
                "ts": format_ts(now),
                "key_id": key.key_id,
                "prev_checkpoint": checkpoint_hash(last) if last is not None else ZERO_HASH,
                "reason": reason,
            }
            cp["sig"] = key.sign(checkpoint_signing_input(cp))
            errors = checkpoint_errors(cp)
            if errors:
                raise RecorderUnavailableError(f"checkpoint is malformed: {errors}")
            try:
                append_line(self.paths.checkpoints, cp)
            except OSError as exc:
                raise RecorderUnavailableError(f"could not write the checkpoint: {exc}") from exc
            self._last_cp = cp
            self._last_cp_time = now
            self._since_cp = 0
            if reason in ANCHOR_REASONS:
                self._anchor_due.add(int(cp["seq"]))
                self._next_anchor_try = None
            self.append(
                "checkpoint",
                attrs={
                    "krewkal.checkpoint.seq": cp["seq"],
                    "krewkal.checkpoint.sha256": checkpoint_hash(cp),
                },
            )
            return cp

    def rotate_key(self) -> tuple[str, str]:
        """Replace the signing key (presence is checked by the caller).

        Writes a key entry signed by the old key, a ``key.rotated`` record, then a
        ``rotation`` checkpoint signed by the new key. Returns (old key id, new key id).
        """
        with self._lock:
            self._check_open()
            old = self._signing_key()
            new = SigningKey.generate()
            now = self._now()
            self.keystore.put(signing_account(self.chain_id, new.key_id), new.seed())
            entry = make_key_entry(self.chain_id, new, old, format_ts(now), replaces=old.key_id)
            try:
                append_line(self.paths.keys, entry)
            except OSError as exc:
                raise RecorderUnavailableError(f"could not write the key entry: {exc}") from exc
            self._key = new
            self.append(
                "key.rotated",
                attrs={"krewkal.key.id": new.key_id, "krewkal.key.replaces": old.key_id},
            )
            self.checkpoint("rotation")
            self.keystore.delete(signing_account(self.chain_id, old.key_id))
            return old.key_id, new.key_id

    def tick(self, *, run_active: bool) -> None:
        """Periodic work: interval checkpoint, and schedule anchors while a run is active.

        The daemon calls this every few seconds; it never does network work itself.
        """
        with self._lock:
            self._check_open()
            now = self._now()
            if (
                self._since_cp > 0
                and self._last_cp_time is not None
                and now - self._last_cp_time >= TIME_INTERVAL
            ):
                self.checkpoint("interval")
            last = self._last_cp
            if (
                run_active
                and self.anchor is not None
                and last is not None
                and int(last["seq"]) > self._last_anchor_seq
                and (
                    self._last_anchor_time is None
                    or now - self._last_anchor_time >= ANCHOR_INTERVAL
                )
            ):
                self._anchor_due.add(int(last["seq"]))

    def anchor_due(self) -> bool:
        """True if checkpoints are waiting to be anchored and no backoff is in force."""
        with self._lock:
            if self.anchor is None or not self._anchor_due:
                return False
            return self._next_anchor_try is None or self._now() >= self._next_anchor_try

    def push_anchors(self, *, force: bool = False) -> AnchorPushResult | None:
        """Push due checkpoints to the anchor remote. None if nothing to do.

        ``force`` pushes the latest checkpoint now (``krewkal recorder anchor push``).
        Network work happens outside the write lock. A failure writes ``anchor.failed``
        and backs off; the checkpoints stay queued.
        """
        with self._lock:
            self._check_open()
            if self.anchor is None:
                return None
            if force and self._last_cp is not None:
                if int(self._last_cp["seq"]) > self._last_anchor_seq:
                    self._anchor_due.add(int(self._last_cp["seq"]))
            elif not force and not self.anchor_due():
                return None
            due = sorted(self._anchor_due)
            if not due:
                return None
            lines = {
                int(parse_line(line)["seq"]): line for line in read_lines(self.paths.checkpoints)
            }
            batch = [(seq, lines[seq]) for seq in due if seq in lines]
            keys = self.paths.keys.read_bytes()
            anchor = self.anchor
        try:
            commit = anchor.push(self.chain_id, batch, keys)
        except AnchorError as exc:
            with self._lock:
                now = self._now()
                self._next_anchor_try = now + self._backoff
                self._backoff = min(self._backoff * 2, BACKOFF_MAX)
                self.append(
                    "anchor.failed",
                    attrs={
                        "error.type": type(exc).__name__,
                        "krewkal.checkpoint.seq": due[-1],
                    },
                )
            return AnchorPushResult(False, None, tuple(due), str(exc))
        with self._lock:
            now = self._now()
            for seq, line in batch:
                append_line(
                    self.paths.anchors,
                    {
                        "commit": commit,
                        "checkpoint_seq": seq,
                        "checkpoint_sha256": checkpoint_hash(parse_line(line)),
                        "ts": format_ts(now),
                        "branch": anchor.config.branch,
                    },
                )
            self._anchor_due.difference_update(due)
            self._last_anchor_seq = max(self._last_anchor_seq, due[-1])
            self._last_anchor_time = now
            self._next_anchor_try = None
            self._backoff = BACKOFF_START
            self.append(
                "anchor.pushed",
                attrs={"krewkal.anchor.commit": commit, "krewkal.checkpoint.seq": due[-1]},
            )
        return AnchorPushResult(True, commit, tuple(due))

    def anchor_status(self) -> dict[str, Any]:
        """``{last_anchor_seq, last_anchor_at}`` for the local API."""
        with self._lock:
            at = self._last_anchor_time
            return {
                "last_anchor_seq": self._last_anchor_seq if self._last_anchor_seq >= 0 else None,
                "last_anchor_at": format_ts(at) if at is not None else None,
            }

    def export(
        self,
        run_id: str,
        out_path: Path,
        inputs: ExportInputs,
        scrub: ScrubPreset = "standard",
    ) -> ExportResult:
        """Write a signed incident bundle for one run (recorder.md section 6).

        Writes an ``export`` checkpoint first, so the run's last record is signed, and an
        ``export.created`` record after. Presence for ``scrub="none"`` is the caller's job.
        Raises ValueError if the chain has no record for ``run_id``.
        """
        if scrub not in ("none", "standard", "strict"):
            raise ValueError(f"unknown scrub preset {scrub!r}")
        with self._lock:
            self._check_open()
            record_lines = read_lines(self.paths.records)
            run_seqs = [
                seq
                for seq, line in enumerate(record_lines)
                if parse_line(line).get("run_id") == run_id
            ]
            if not run_seqs:
                raise ValueError(f"no records for run {run_id}")
            self.checkpoint("export")
            first, last = run_seqs[0], run_seqs[-1]
            cp_lines = [
                (int(parse_line(line)["seq"]), line) for line in read_lines(self.paths.checkpoints)
            ]
            to_seq = min(seq for seq, _ in cp_lines if seq >= last)
            before = [item for item in cp_lines if item[0] < first][-1:]
            covering = before + [item for item in cp_lines if first <= item[0] <= to_seq]
            cp_seqs = {seq for seq, _ in covering}
            anchors = [
                line
                for line in read_lines(self.paths.anchors)
                if parse_line(line).get("checkpoint_seq") in cp_seqs
            ]
            now = self._now()
            bundle_id = new_id("bdl", now)
            chain = ChainSlice(
                chain_id=self.chain_id,
                run_id=run_id,
                from_seq=first,
                to_seq=to_seq,
                records=record_lines[first : to_seq + 1],
                checkpoints=[line for _, line in covering],
                keys=read_lines(self.paths.keys),
                anchors=anchors,
            )
            header = (bundle_id, format_ts(now))
            data, manifest = build_bundle(chain, inputs, scrub, self._signing_key(), header)
            _write_private(out_path, data)
            manifest_sha = sha256_bytes(canonical(manifest))
            self.append(
                "export.created",
                run_id=run_id,
                attrs={
                    "krewkal.bundle.id": bundle_id,
                    "krewkal.bundle.sha256": manifest_sha,
                    "krewkal.bundle.scrub": scrub,
                },
            )
            return ExportResult(bundle_id, out_path, manifest_sha, first, to_seq)

    def close(self) -> None:
        """Write ``daemon.stopped`` and a ``shutdown`` checkpoint, then release the lock."""
        with self._lock:
            if self.closed:
                return
            try:
                self.append("daemon.stopped")
                self.checkpoint("shutdown")
            finally:
                self.closed = True
                self._release()

    def __enter__(self) -> Recorder:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def _write_private(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path`` with mode 0600 through a temporary file and rename."""
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _utc_now() -> datetime:
    return datetime.now(UTC)
