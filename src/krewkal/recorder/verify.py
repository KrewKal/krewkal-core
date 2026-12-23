"""Offline verification of a recorder chain or an incident bundle.

Implements the algorithm in docs/contracts/recorder.md section 7. The verifier reads
bytes only; it never trusts a field before checking it, and it never writes anything.

Findings have a severity:

- ``fail``: the evidence was changed, removed, reordered or forged (or cannot be read).
- ``gap``: the evidence is intact but incomplete, for example records after the last
  signed checkpoint or a period when the recorder was not running.
- ``info``: context for the reader.

The report status is ``fail`` if any finding fails, ``pass_with_gaps`` if any is a gap,
and ``pass`` otherwise. CLI exit codes follow docs/contracts/cli.md: 0, 1 and 6.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Final, Literal

from krewkal.recorder.anchor import AnchorView
from krewkal.recorder.canonical import ZERO_HASH, canonical, sha256_bytes
from krewkal.recorder.files import parse_line, read_lines
from krewkal.recorder.hashing import (
    checkpoint_hash,
    checkpoint_signing_input,
    content_hash,
    record_hash,
)
from krewkal.recorder.ids import parse_ts
from krewkal.recorder.keys import TrustedKey, resolve_key_path, signature_ok
from krewkal.recorder.validate import checkpoint_errors, record_errors

__all__ = [
    "EXIT_FAIL",
    "EXIT_GAPS",
    "EXIT_PASS",
    "ChainData",
    "ContentLine",
    "Finding",
    "Severity",
    "VerifyReport",
    "local_chain_data",
    "parse_content_lines",
    "verify_chain",
]

Severity = Literal["fail", "gap", "info"]

EXIT_PASS: Final = 0
EXIT_FAIL: Final = 1
EXIT_GAPS: Final = 6
STALE_AFTER: Final = timedelta(minutes=5)
_GAP_TYPES: Final = frozenset({"heartbeat.gap", "chain.gap"})


@dataclass(frozen=True)
class Finding:
    """One verify finding. ``code`` is stable; ``message`` is for people."""

    severity: Severity
    code: str
    message: str
    seq: int | None = None

    def to_json(self) -> dict[str, Any]:
        """JSON form for ``--json`` output and the local API."""
        out: dict[str, Any] = {"severity": self.severity, "code": self.code}
        out["message"] = self.message
        if self.seq is not None:
            out["seq"] = self.seq
        return out


@dataclass(frozen=True)
class ContentLine:
    """One parsed line of ``content/posts.jsonl`` or ``content/lessons.jsonl``."""

    kind: str
    item_id: str
    content_sha256: str
    scrubbed: bool
    content: Any


@dataclass
class ChainData:
    """The raw lines a verifier checks, from a local recorder directory or a bundle."""

    chain_id: str | None
    records: list[bytes]
    checkpoints: list[bytes]
    keys: list[bytes]
    anchors: list[bytes] = field(default_factory=list)
    bundle: bool = False
    run_id: str | None = None
    from_seq: int | None = None
    to_seq: int | None = None
    content: list[ContentLine] = field(default_factory=list)
    task_bytes: bytes | None = None


@dataclass
class VerifyReport:
    """Outcome of one verify."""

    findings: list[Finding] = field(default_factory=list)
    chain_id: str | None = None
    records_checked: int = 0
    head_seq: int | None = None
    last_checkpoint_seq: int | None = None
    key_ids: list[str] = field(default_factory=list)

    def add(self, severity: Severity, code: str, message: str, seq: int | None = None) -> None:
        """Append a finding."""
        self.findings.append(Finding(severity, code, message, seq))

    @property
    def status(self) -> str:
        """``pass``, ``fail`` or ``pass_with_gaps``."""
        severities = {f.severity for f in self.findings}
        if "fail" in severities:
            return "fail"
        if "gap" in severities:
            return "pass_with_gaps"
        return "pass"

    @property
    def exit_code(self) -> int:
        """CLI exit code for this status (docs/contracts/cli.md section 1)."""
        return {"pass": EXIT_PASS, "fail": EXIT_FAIL}.get(self.status, EXIT_GAPS)

    def to_json(self) -> dict[str, Any]:
        """JSON form for ``--json`` output and the local API."""
        return {
            "status": self.status,
            "chain_id": self.chain_id,
            "records_checked": self.records_checked,
            "head_seq": self.head_seq,
            "last_checkpoint_seq": self.last_checkpoint_seq,
            "key_ids": list(self.key_ids),
            "findings": [f.to_json() for f in self.findings],
        }


def _strict_parse(line: bytes) -> tuple[Any, str | None]:
    """Parse a line and require it to be in canonical form. Returns (value, problem)."""
    try:
        value = parse_line(line)
    except (ValueError, UnicodeDecodeError) as exc:
        return None, f"is not valid JSON: {exc}"
    try:
        if canonical(value) != line:
            return value, "is not in canonical form"
    except (TypeError, ValueError) as exc:
        return value, f"is not canonical JSON: {exc}"
    return value, None


def verify_chain(
    data: ChainData,
    *,
    pins: Sequence[str] = (),
    anchor_view: AnchorView | None = None,
    now: datetime | None = None,
    daemon_running: bool = False,
) -> VerifyReport:
    """Run recorder.md section 7 steps 1 and 3 to 8 over ``data``.

    Step 2 (the bundle manifest) is done by :func:`krewkal.recorder.bundle.verify_bundle`,
    which adds its findings to the report this returns.
    """
    run = _Verification(data, VerifyReport(chain_id=data.chain_id))
    run.keys(pins)
    run.records()
    run.checkpoints()
    run.checkpoint_records()
    run.coverage(now if daemon_running else None)
    for seq, record in sorted(run.recs.items()):
        if record["type"] in _GAP_TYPES:
            run.report.add("gap", record["type"], "the recorder was not running for a period", seq)
    if data.bundle:
        run.content()
    if anchor_view is not None:
        run.anchors(anchor_view)
    return run.report


class _StopCheckError(Exception):
    """Stops a checking loop at the first failure; the finding is already recorded."""


class _Verification:
    """State shared by the verify steps for one chain."""

    def __init__(self, data: ChainData, report: VerifyReport) -> None:
        self.data = data
        self.report = report
        self.path: list[TrustedKey] = []
        self.recs: dict[int, dict[str, Any]] = {}
        self.cps: dict[int, tuple[dict[str, Any], bytes]] = {}

    def fail(self, code: str, message: str, seq: int | None = None) -> _StopCheckError:
        """Record a failure and return the exception that stops the current loop."""
        self.report.add("fail", code, message, seq)
        return _StopCheckError(code)

    # ----- step 1: keys --------------------------------------------------------------------

    def keys(self, pins: Sequence[str]) -> None:
        """Parse keys.jsonl and walk the key path from the first key."""
        entries: list[dict[str, Any]] = []
        for index, line in enumerate(self.data.keys):
            value, problem = _strict_parse(line)
            if problem is not None or not isinstance(value, dict):
                self.fail("bad_key", f"keys.jsonl line {index + 1} {problem or 'is bad'}")
                return
            entries.append(value)
        if not entries:
            self.fail("bad_key", "keys.jsonl is empty")
            return
        if self.data.chain_id is None:
            first = entries[0].get("chain_id")
            self.data.chain_id = first if isinstance(first, str) else None
            self.report.chain_id = self.data.chain_id
        self.path, errors = resolve_key_path(entries, self.data.chain_id or "")
        for error in errors:
            self.fail("bad_key", error)
        self.report.key_ids = [k.key_id for k in self.path]
        for pin in pins:
            if pin not in self.report.key_ids:
                self.fail("untrusted_key", f"pinned key {pin} is not on the key path")

    # ----- step 3: records -----------------------------------------------------------------

    def records(self) -> None:
        """Check every record in order and keep the ones that verify, up to a failure."""
        prev: dict[str, Any] | None = None
        try:
            for index, line in enumerate(self.data.records):
                prev = self._record(f"records.jsonl line {index + 1}", line, prev)
        except _StopCheckError:
            pass
        self.report.records_checked = len(self.recs)
        self.report.head_seq = max(self.recs) if self.recs else None
        data = self.data
        if (
            data.bundle
            and data.to_seq is not None
            and self.recs
            and len(self.recs) == len(data.records)
            and max(self.recs) != data.to_seq
        ):
            self.fail("range_mismatch", "records do not end at the manifest to_seq")

    def _record(self, where: str, line: bytes, prev: dict[str, Any] | None) -> dict[str, Any]:
        value, problem = _strict_parse(line)
        if problem is not None or not isinstance(value, dict):
            raise self.fail("bad_record", f"{where} {problem or 'is not an object'}")
        raw_seq = value.get("seq")
        seq = raw_seq if isinstance(raw_seq, int) else None
        errors = record_errors(value)
        if errors or seq is None:
            raise self.fail("bad_record", f"{where}: {'; '.join(errors)}", seq)
        if value["chain_id"] != self.data.chain_id:
            raise self.fail("wrong_chain", f"{where}: chain_id does not match", seq)
        if prev is not None:
            expected = int(prev["seq"]) + 1
        elif self.data.bundle and self.data.from_seq is not None:
            expected = self.data.from_seq
        else:
            expected = 0
        if seq != expected:
            raise self.fail("seq_break", f"{where}: seq {seq}, expected {expected}", seq)
        if prev is not None and value["prev"] != prev["hash"]:
            raise self.fail("prev_mismatch", f"{where}: prev does not match", seq)
        if record_hash(value) != value["hash"]:
            raise self.fail("hash_mismatch", f"{where}: hash does not match content", seq)
        self.recs[seq] = value
        return value

    # ----- step 4: checkpoints -------------------------------------------------------------

    def checkpoints(self) -> None:
        """Check signatures, links, key order and head hashes of every checkpoint."""
        state = _CheckpointState(None if self.data.bundle else ZERO_HASH)
        try:
            for index, line in enumerate(self.data.checkpoints):
                self._checkpoint(f"checkpoints.jsonl line {index + 1}", line, state)
        except _StopCheckError:
            pass
        if self.cps:
            self.report.last_checkpoint_seq = max(self.cps)

    def _checkpoint(self, where: str, line: bytes, state: _CheckpointState) -> None:
        value, problem = _strict_parse(line)
        if problem is not None or not isinstance(value, dict):
            raise self.fail("bad_checkpoint", f"{where} {problem or 'is not an object'}")
        errors = checkpoint_errors(value)
        if errors:
            raise self.fail("bad_checkpoint", f"{where}: {'; '.join(errors)}")
        seq = int(value["seq"])
        if value["chain_id"] != self.data.chain_id:
            raise self.fail("wrong_chain", f"{where}: chain_id does not match", seq)
        if seq <= state.seq:
            raise self.fail("checkpoint_order", f"{where}: seq does not increase", seq)
        key = next((k for k in self.path if k.key_id == value["key_id"]), None)
        if key is None:
            raise self.fail("untrusted_key", f"{where}: key {value['key_id']} is not trusted", seq)
        if key.index < state.key_index:
            raise self.fail("retired_key", f"{where}: signed by a key already rotated", seq)
        if not signature_ok(key.public_raw, checkpoint_signing_input(value), value["sig"]):
            raise self.fail("bad_signature", f"{where}: signature does not verify", seq)
        if state.prev_hash is not None and value["prev_checkpoint"] != state.prev_hash:
            raise self.fail("checkpoint_link", f"{where}: prev_checkpoint does not link", seq)
        self._checkpoint_head(where, value, seq)
        self.cps[seq] = (value, line)
        state.prev_hash = checkpoint_hash(value)
        state.seq = seq
        state.key_index = key.index

    def _checkpoint_head(self, where: str, value: Mapping[str, Any], seq: int) -> None:
        recs = self.recs
        first = min(recs) if recs else None
        if self.data.bundle and (first is None or seq < first):
            # The checkpoint before a bundle's range: link it to the first record if adjacent.
            if first is not None and seq == first - 1 and recs[first]["prev"] != value["head_hash"]:
                raise self.fail("prev_mismatch", "the first bundled record does not link", seq)
            return
        record = recs.get(seq)
        if record is None:
            beyond = not recs or seq > max(recs)
            code = "missing_records" if beyond else "record_unverified"
            raise self.fail(code, f"{where}: record {seq} is missing or did not verify", seq)
        if record["hash"] != value["head_hash"]:
            raise self.fail("head_mismatch", f"{where}: head_hash does not match", seq)

    def checkpoint_records(self) -> None:
        """Every ``checkpoint`` record must match a checkpoint line, and the reverse."""
        by_hash = {checkpoint_hash(cp): seq for seq, (cp, _) in self.cps.items()}
        lowest = min(self.cps) if self.cps else None
        referenced: set[int] = set()
        for seq, record in sorted(self.recs.items()):
            if record["type"] != "checkpoint":
                continue
            cp_seq = record["attrs"].get("krewkal.checkpoint.seq")
            if (
                isinstance(cp_seq, int)
                and by_hash.get(record["attrs"].get("krewkal.checkpoint.sha256")) == cp_seq
            ):
                referenced.add(cp_seq)
            elif not (
                self.data.bundle
                and isinstance(cp_seq, int)
                and lowest is not None
                and cp_seq < lowest
            ):
                self.fail(
                    "missing_checkpoint",
                    f"record {seq} refers to checkpoint {cp_seq}, which is missing or different",
                    seq,
                )
        if self.recs:
            self._unreferenced(set(self.cps) - referenced)

    def _unreferenced(self, seqs: set[int]) -> None:
        first, last = min(self.recs), max(self.recs)
        for cp_seq in sorted(seqs):
            if cp_seq < first or cp_seq > last or (self.data.bundle and cp_seq == last):
                continue
            if cp_seq == last:
                # ADR 0028: the recorder writes a checkpoint and its record under one lock
                # and completes an interrupted pair when it next opens the chain, so a
                # chain that ends at a checkpoint has had its last record removed. The one
                # innocent cause, a crash between the two writes, lasts only until the
                # daemon starts again.
                self.fail(
                    "checkpoint_record_missing",
                    f"no record follows checkpoint {cp_seq}: the last record was removed, "
                    "or the recorder stopped between its two writes and has not run since "
                    "(start the daemon once, then verify again)",
                    cp_seq,
                )
            else:
                self.fail(
                    "checkpoint_record_missing",
                    f"record {cp_seq + 1} should refer to checkpoint {cp_seq}",
                    cp_seq + 1,
                )

    # ----- step 5: coverage ----------------------------------------------------------------

    def coverage(self, now: datetime | None) -> None:
        """Report unsigned records after the last checkpoint and a stale last checkpoint.

        ``now`` is given only when the daemon is running (``--local``).
        """
        if not self.recs:
            if not self.data.records:
                self.report.add("info", "empty_chain", "the chain has no records")
            return
        last = max(self.recs)
        signed = max(self.cps) if self.cps else -1
        tail = [self.recs[s] for s in range(signed + 1, last + 1) if s in self.recs]
        only_marker = (
            len(tail) == 1
            and tail[0]["type"] == "checkpoint"
            and tail[0]["attrs"].get("krewkal.checkpoint.seq") == signed
        )
        if tail and not only_marker:
            self.report.add(
                "gap",
                "unsigned_tail",
                f"{len(tail)} records after the last signed checkpoint are not signed yet",
                tail[0]["seq"],
            )
        if now is not None and self.cps and now - parse_ts(self.cps[signed][0]["ts"]) > STALE_AFTER:
            self.report.add(
                "gap", "stale_checkpoint", "the last checkpoint is older than 5 minutes"
            )

    # ----- step 7: content -----------------------------------------------------------------

    def content(self) -> None:
        """Check bundled posts, lessons and the task file against their records."""
        known: dict[tuple[str, str], set[str]] = {}
        id_attr = {
            "post.created": ("post", "krewkal.post.id"),
            "lesson.kept": ("lesson", "krewkal.lesson.id"),
        }
        for record in self.recs.values():
            if record["type"] not in id_attr:
                continue
            kind, attr = id_attr[record["type"]]
            item, digest = record["attrs"].get(attr), record["attrs"].get("krewkal.content_sha256")
            if isinstance(item, str) and isinstance(digest, str):
                known.setdefault((kind, item), set()).add(digest)
        for line in self.data.content:
            self._content_line(line, known.get((line.kind, line.item_id)))
        self._task_file()

    def _content_line(self, line: ContentLine, digests: set[str] | None) -> None:
        label = f"{line.kind} {line.item_id}"
        if digests is None:
            self.fail("content_unrecorded", f"{label} has no matching record")
        elif line.content_sha256 not in digests:
            self.fail("content_mismatch", f"{label} has a different hash than its record")
        elif not line.scrubbed:
            try:
                actual = content_hash(line.content)
            except (TypeError, ValueError):
                actual = ""
            if actual != line.content_sha256:
                self.fail("content_mismatch", f"{label} was changed after it was recorded")

    def _task_file(self) -> None:
        data = self.data
        if data.task_bytes is None or data.run_id is None:
            return
        for record in self.recs.values():
            if record["type"] == "run.started" and record.get("run_id") == data.run_id:
                expected = record["attrs"].get("krewkal.task.sha256")
                if isinstance(expected, str) and sha256_bytes(data.task_bytes) != expected:
                    self.fail("content_mismatch", "task.md differs from the file hashed at start")

    # ----- step 8: anchors -----------------------------------------------------------------

    def anchors(self, view: AnchorView) -> None:
        """Compare local or bundled checkpoints and keys with the anchor branch."""
        if view.head is None or not view.checkpoints:
            self.report.add(
                "gap", "no_anchor", "the anchor branch holds no checkpoint for this chain"
            )
            return
        local_keys = b"".join(line + b"\n" for line in self.data.keys)
        if any(not local_keys.startswith(content) for content in view.keys):
            self.fail("anchor_mismatch", "anchored keys.jsonl is not a prefix of the keys")
        local_max = max(self.cps) if self.cps else -1
        local_min = min(self.cps) if self.cps else -1
        for seq, contents in sorted(view.checkpoints.items()):
            if len(contents) > 1:
                self.fail("anchor_rewritten", f"anchored checkpoint {seq} was changed", seq)
            if seq > local_max:
                if not self.data.bundle:
                    self.fail(
                        "truncated",
                        f"the anchor holds checkpoint {seq}, beyond the chain's {local_max}",
                        seq,
                    )
                continue
            if self.data.bundle and seq < local_min:
                continue
            local = self.cps.get(seq)
            if local is None:
                self.fail("anchor_mismatch", f"anchored checkpoint {seq} is missing here", seq)
            elif any(c.rstrip(b"\n") != local[1] for c in contents):
                self.fail("anchor_mismatch", f"anchored checkpoint {seq} differs", seq)
        anchored = max(view.checkpoints)
        self.report.add("info", "anchored", f"latest anchored checkpoint is {anchored}", anchored)


@dataclass
class _CheckpointState:
    prev_hash: str | None
    seq: int = -1
    key_index: int = -1


def parse_content_lines(kind: str, lines: Iterable[bytes]) -> tuple[list[ContentLine], list[str]]:
    """Parse bundle content lines. Returns the lines and any problems found."""
    out: list[ContentLine] = []
    problems: list[str] = []
    for index, line in enumerate(lines):
        value, problem = _strict_parse(line)
        ok = (
            problem is None
            and isinstance(value, dict)
            and set(value) == {"kind", "id", "content_sha256", "scrubbed", "content"}
            and value["kind"] == kind
            and isinstance(value["id"], str)
            and isinstance(value["content_sha256"], str)
            and isinstance(value["scrubbed"], bool)
        )
        if not ok:
            problems.append(f"content/{kind}s.jsonl line {index + 1} is malformed")
            continue
        assert isinstance(value, dict)  # noqa: S101 - checked above
        out.append(
            ContentLine(
                kind, value["id"], value["content_sha256"], value["scrubbed"], value["content"]
            )
        )
    return out, problems


def local_chain_data(directory: Path) -> ChainData:
    """Read ``records``, ``checkpoints``, ``keys`` and ``anchors`` from a recorder directory.

    A missing ``chain_id`` file is allowed (the chain id then comes from the first key);
    unreadable files raise OSError.
    """
    base = directory
    chain_file = base / "chain_id"
    chain_id = chain_file.read_text(encoding="ascii").strip() if chain_file.exists() else None
    # Checkpoints first, then records: the recorder appends a checkpoint and then its
    # record, so records read afterwards normally hold the record of every checkpoint
    # read. If the last checkpoint still has no record after it, a running daemon may be
    # between the two writes; read the records once more after a moment.
    checkpoints = read_lines(base / "checkpoints.jsonl")
    records = read_lines(base / "records.jsonl")
    if checkpoints and records and _ends_at_checkpoint(checkpoints[-1], records[-1]):
        time.sleep(_RECHECK_DELAY_S)
        records = read_lines(base / "records.jsonl")
    return ChainData(
        chain_id=chain_id,
        records=records,
        checkpoints=checkpoints,
        keys=read_lines(base / "keys.jsonl"),
        anchors=read_lines(base / "anchors.jsonl"),
    )


_RECHECK_DELAY_S: Final = 0.2


def _ends_at_checkpoint(checkpoint_line: bytes, record_line: bytes) -> bool:
    try:
        cp_seq = parse_line(checkpoint_line).get("seq")
        rec_seq = parse_line(record_line).get("seq")
    except (ValueError, UnicodeDecodeError, AttributeError):
        return False
    return isinstance(cp_seq, int) and isinstance(rec_seq, int) and cp_seq >= rec_seq
