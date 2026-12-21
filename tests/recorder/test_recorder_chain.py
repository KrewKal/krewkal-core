"""Recorder writing: records, checkpoints, rotation, locking, file modes, content-free rule."""

from __future__ import annotations

import json
import stat
from pathlib import Path
from typing import Any

import pytest

from krewkal.recorder import (
    FileKeyStore,
    Recorder,
    RecorderPaths,
    RecorderUnavailableError,
    RecordRejectedError,
    record_hash,
    verify_local,
)
from krewkal.recorder.recorder import COUNT_INTERVAL, signing_account
from tests.recorder.recorder_helpers import AGENT, RUN_A, Clock, write_run


def _lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_create_writes_start_record_and_first_checkpoint(recorder: Recorder, home: Path) -> None:
    paths = RecorderPaths(home)
    records = _lines(paths.records)
    assert [r["type"] for r in records] == ["daemon.started", "checkpoint"]
    assert records[0]["seq"] == 0
    assert records[0]["prev"] == "sha256:" + "0" * 64
    assert records[0]["attrs"]["krewkal.daemon.pid"] == 4242
    assert records[1]["prev"] == records[0]["hash"]
    assert all(record_hash(r) == r["hash"] for r in records)
    checkpoints = _lines(paths.checkpoints)
    assert len(checkpoints) == 1
    assert checkpoints[0]["seq"] == 0
    assert checkpoints[0]["head_hash"] == records[0]["hash"]
    assert paths.chain_id.read_text().strip() == recorder.chain_id


def test_files_are_private(recorder: Recorder, home: Path) -> None:
    paths = RecorderPaths(home)
    assert stat.S_IMODE(paths.directory.stat().st_mode) == 0o700
    for path in (paths.records, paths.checkpoints, paths.keys, paths.chain_id):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_create_refuses_existing_chain(home: Path, store: FileKeyStore, clock: Clock) -> None:
    Recorder.create(home, store, clock=clock).close()
    with pytest.raises(RecorderUnavailableError, match="already exists"):
        Recorder.create(home, store, clock=clock)


def test_second_writer_is_refused(recorder: Recorder, home: Path, store: FileKeyStore) -> None:
    with pytest.raises(RecorderUnavailableError, match="another process"):
        Recorder.open(home, store)


def test_reopen_continues_chain(home: Path, store: FileKeyStore, clock: Clock) -> None:
    rec = Recorder.create(home, store, clock=clock)
    write_run(rec)
    head = rec.head_seq
    rec.close()
    rec = Recorder.open(home, store, clock=clock)
    assert rec.head_seq > head
    rec.append("heartbeat")
    rec.close()
    assert verify_local(home).status == "pass"


def test_open_refuses_missing_signing_key(home: Path, store: FileKeyStore, clock: Clock) -> None:
    rec = Recorder.create(home, store, clock=clock)
    rec.close()
    store.delete(signing_account(rec.chain_id, rec.key_id))
    with pytest.raises(RecorderUnavailableError, match="not in the key store"):
        Recorder.open(home, store, clock=clock)


def test_open_refuses_partial_last_line(home: Path, store: FileKeyStore, clock: Clock) -> None:
    Recorder.create(home, store, clock=clock).close()
    with RecorderPaths(home).records.open("ab") as handle:
        handle.write(b'{"schema":')
    with pytest.raises(RecorderUnavailableError, match="partial line"):
        Recorder.open(home, store, clock=clock)


def test_file_key_store_warns(recorder: Recorder) -> None:
    assert any("not the OS keychain" in w for w in recorder.warnings)


def test_count_checkpoint(recorder: Recorder, home: Path) -> None:
    before = len(_lines(RecorderPaths(home).checkpoints))
    for _ in range(COUNT_INTERVAL):
        recorder.append("heartbeat")
    checkpoints = _lines(RecorderPaths(home).checkpoints)
    assert len(checkpoints) == before + 1
    assert checkpoints[-1]["reason"] == "count"


def test_interval_checkpoint(recorder: Recorder, clock: Clock, home: Path) -> None:
    recorder.append("heartbeat")
    clock.advance(30)
    recorder.tick(run_active=False)
    assert _lines(RecorderPaths(home).checkpoints)[-1]["reason"] == "state_change"
    clock.advance(31)
    recorder.tick(run_active=False)
    assert _lines(RecorderPaths(home).checkpoints)[-1]["reason"] == "interval"


def test_checkpoints_link_and_name_their_record(recorder: Recorder, home: Path) -> None:
    write_run(recorder)
    recorder.checkpoint("incident")
    paths = RecorderPaths(home)
    records = {r["seq"]: r for r in _lines(paths.records)}
    for cp in _lines(paths.checkpoints):
        marker = records[cp["seq"] + 1]
        assert marker["type"] == "checkpoint"
        assert marker["attrs"]["krewkal.checkpoint.seq"] == cp["seq"]


def test_checkpoint_signs_the_previous_marker(recorder: Recorder) -> None:
    first = recorder.checkpoint("state_change")
    assert recorder.checkpoint("state_change")["seq"] == first["seq"] + 1
    with pytest.raises(ValueError, match="unknown checkpoint reason"):
        recorder.checkpoint("whenever")


def test_rotation(recorder: Recorder, home: Path, store: FileKeyStore) -> None:
    old_id = recorder.key_id
    old, new = recorder.rotate_key()
    assert old == old_id
    assert new == recorder.key_id != old
    keys = _lines(RecorderPaths(home).keys)
    assert keys[1]["replaces"] == old
    assert keys[1]["signed_by"] == old
    assert store.get(signing_account(recorder.chain_id, old)) is None
    checkpoints = _lines(RecorderPaths(home).checkpoints)
    assert checkpoints[-1]["reason"] == "rotation"
    assert checkpoints[-1]["key_id"] == new
    recorder.append("heartbeat")
    recorder.close()
    report = verify_local(home, pins=[old])
    assert report.status == "pass", report.to_json()
    assert report.key_ids == [old, new]


@pytest.mark.parametrize(
    ("attrs", "reason"),
    [
        ({"krewkal.latency_ms": 1.5}, "float"),
        ({"krewkal.post.body": "hello"}, "names content"),
        ({"gen_ai.prompt": "x"}, "names content"),
        ({"krewkal.note": "x" * 300}, "longer than 256"),
        ({"krewkal.note": "caf\u00e9"}, "not printable ASCII"),
        ({"krewkal.note": "a\x7f"}, "not printable ASCII"),
        ({"krewkal.note": "a\nb"}, "not printable ASCII"),
        ({"krewkal.big": 2**60}, "2\\*\\*53"),
        ({"krewkal.ids": ["a"] * 33}, "more than 32"),
        ({"krewkal.obj": {"a": 1}}, "type dict"),
        ({"custom.key": 1}, "allowed namespace"),
        ({"krewkal.Upper": 1}, "allowed namespace"),
    ],
)
def test_content_free_rule_refuses(
    recorder: Recorder, home: Path, attrs: dict[str, Any], reason: str
) -> None:
    before = RecorderPaths(home).records.read_bytes()
    with pytest.raises(RecordRejectedError, match=reason):
        recorder.append("decision", actor=AGENT, attrs=attrs, run_id=RUN_A)
    assert RecorderPaths(home).records.read_bytes() == before


def test_bad_envelope_refused(recorder: Recorder) -> None:
    with pytest.raises(RecordRejectedError, match="not allowed"):
        recorder.append("made.up")
    with pytest.raises(RecordRejectedError, match="agent_ref and tool"):
        recorder.append("decision", actor={"kind": "agent"})
    with pytest.raises(RecordRejectedError, match="run_id"):
        recorder.append("decision", run_id="run_bad")
    assert isinstance(RecordRejectedError(["x"]), RecorderUnavailableError)


def test_closed_recorder_refuses(home: Path, store: FileKeyStore, clock: Clock) -> None:
    rec = Recorder.create(home, store, clock=clock)
    rec.close()
    rec.close()
    with pytest.raises(RecorderUnavailableError, match="closed"):
        rec.append("heartbeat")
    records = _lines(RecorderPaths(home).records)
    assert records[-2]["type"] == "daemon.stopped"
    assert _lines(RecorderPaths(home).checkpoints)[-1]["reason"] == "shutdown"


def test_naive_clock_refused(home: Path, store: FileKeyStore) -> None:
    from datetime import datetime

    with pytest.raises(RecorderUnavailableError, match="timezone-aware"):
        Recorder.create(home, store, clock=lambda: datetime(2026, 1, 1))
