"""Offline verify: tamper cases for edits, deletions, truncation, reordering and forgery."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from krewkal.recorder import FileKeyStore, Recorder, RecorderPaths, verify_local
from krewkal.recorder.canonical import canonical
from krewkal.recorder.hashing import checkpoint_hash, checkpoint_signing_input, record_hash
from krewkal.recorder.keys import SigningKey, make_key_entry
from krewkal.recorder.verify import local_chain_data, verify_chain
from tests.recorder.recorder_helpers import RUN_A, Clock, write_run


@pytest.fixture
def chain(home: Path, store: FileKeyStore, clock: Clock) -> RecorderPaths:
    """A closed chain with two runs, a rotation-free key path and every record signed."""
    rec = Recorder.create(home, store, clock=clock)
    write_run(rec, decisions=6)
    clock.advance(5)
    write_run(rec, run_id="run_01JF8Z0A1B2C3D4E5F6G7H8J9M", decisions=4)
    rec.close()
    return RecorderPaths(home)


def _codes(home: Path, **kwargs: Any) -> set[str]:
    return {f.code for f in verify_local(home, **kwargs).findings if f.severity == "fail"}


def _rewrite(path: Path, lines: list[bytes]) -> None:
    path.write_bytes(b"".join(line + b"\n" for line in lines))


def _resign_tail(paths: RecorderPaths, records: list[bytes], key: SigningKey) -> None:
    """What an attacker with the signing key does after truncating: re-sign the new head."""
    head = json.loads(records[-1])
    cps = [json.loads(c) for c in paths.checkpoints.read_bytes().splitlines()]
    kept = [c for c in cps if c["seq"] < head["seq"]]
    forged: dict[str, Any] = {
        "schema": "krewkal.checkpoint/1",
        "chain_id": head["chain_id"],
        "seq": head["seq"],
        "head_hash": head["hash"],
        "ts": head["ts"],
        "key_id": key.key_id,
        "prev_checkpoint": checkpoint_hash(kept[-1]),
        "reason": "shutdown",
    }
    forged["sig"] = key.sign(checkpoint_signing_input(forged))
    marker: dict[str, Any] = {
        "schema": "krewkal.record/1",
        "chain_id": head["chain_id"],
        "seq": head["seq"] + 1,
        "record_id": head["record_id"],
        "ts": head["ts"],
        "type": "checkpoint",
        "actor": {"kind": "daemon"},
        "attrs": {
            "krewkal.checkpoint.seq": head["seq"],
            "krewkal.checkpoint.sha256": checkpoint_hash(forged),
        },
        "prev": head["hash"],
    }
    marker["hash"] = record_hash(marker)
    _rewrite(paths.records, [*records, canonical(marker)])
    _rewrite(paths.checkpoints, [canonical(c) for c in [*kept, forged]])


def test_clean_chain_passes(chain: RecorderPaths, home: Path) -> None:
    report = verify_local(home)
    assert report.status == "pass", report.to_json()
    assert report.exit_code == 0
    assert report.records_checked == len(chain.records.read_bytes().splitlines())


def test_one_byte_change_fails_at_that_seq(chain: RecorderPaths, home: Path) -> None:
    lines = chain.records.read_bytes().splitlines()
    target = 5
    lines[target] = lines[target].replace(b'"deny"', b'"pass"', 1)
    if b'"pass"' not in lines[target]:
        lines[target] = lines[target].replace(b"proceed", b"proceex", 1)
    _rewrite(chain.records, lines)
    report = verify_local(home)
    assert report.status == "fail"
    first = next(f for f in report.findings if f.severity == "fail")
    assert first.code == "hash_mismatch"
    assert first.seq == target
    assert report.exit_code == 1


def test_non_canonical_rewrite_fails(chain: RecorderPaths, home: Path) -> None:
    lines = chain.records.read_bytes().splitlines()
    value = json.loads(lines[3])
    lines[3] = json.dumps(value, sort_keys=True).encode()  # same values, different bytes
    _rewrite(chain.records, lines)
    assert "bad_record" in _codes(home)


def test_rehashed_edit_breaks_the_link(chain: RecorderPaths, home: Path) -> None:
    lines = chain.records.read_bytes().splitlines()
    value = json.loads(lines[4])
    value["attrs"]["krewkal.decision.outcome"] = "allow_everything"
    value["hash"] = record_hash(value)
    lines[4] = canonical(value)
    _rewrite(chain.records, lines)
    assert "prev_mismatch" in _codes(home)


def test_deleted_record_fails(chain: RecorderPaths, home: Path) -> None:
    lines = chain.records.read_bytes().splitlines()
    del lines[6]
    _rewrite(chain.records, lines)
    assert "seq_break" in _codes(home)


def test_reordered_records_fail(chain: RecorderPaths, home: Path) -> None:
    lines = chain.records.read_bytes().splitlines()
    lines[4], lines[5] = lines[5], lines[4]
    _rewrite(chain.records, lines)
    assert "seq_break" in _codes(home)


def test_truncation_without_resign_fails(chain: RecorderPaths, home: Path) -> None:
    lines = chain.records.read_bytes().splitlines()
    _rewrite(chain.records, lines[:-10])
    assert "missing_records" in _codes(home)


def test_truncation_with_resign_passes_offline(
    chain: RecorderPaths, home: Path, store: FileKeyStore
) -> None:
    """recorder.md section 8: steps 1 to 7 pass; only an anchor exposes this."""
    chain_id = chain.chain_id.read_text().strip()
    keys = [json.loads(k) for k in chain.keys.read_bytes().splitlines()]
    from krewkal.recorder.recorder import signing_account

    seed = store.get(signing_account(chain_id, keys[-1]["key_id"]))
    assert seed is not None
    lines = chain.records.read_bytes().splitlines()
    _resign_tail(chain, lines[:-10], SigningKey.from_seed(seed))
    assert verify_local(home).status == "pass"


def test_deleted_checkpoint_line_fails(chain: RecorderPaths, home: Path) -> None:
    cps = chain.checkpoints.read_bytes().splitlines()
    del cps[1]
    _rewrite(chain.checkpoints, cps)
    codes = _codes(home)
    assert codes & {"checkpoint_link", "missing_checkpoint"}


def test_reordered_checkpoints_fail(chain: RecorderPaths, home: Path) -> None:
    cps = chain.checkpoints.read_bytes().splitlines()
    cps[1], cps[2] = cps[2], cps[1]
    _rewrite(chain.checkpoints, cps)
    assert _codes(home) & {"checkpoint_order", "checkpoint_link"}


def test_checkpoint_signed_by_outside_key_fails(chain: RecorderPaths, home: Path) -> None:
    cps = [json.loads(c) for c in chain.checkpoints.read_bytes().splitlines()]
    other = SigningKey.generate()
    cps[-1]["key_id"] = other.key_id
    cps[-1]["sig"] = other.sign(checkpoint_signing_input(cps[-1]))
    _rewrite(chain.checkpoints, [canonical(c) for c in cps])
    assert "untrusted_key" in _codes(home)


def test_bad_signature_fails(chain: RecorderPaths, home: Path) -> None:
    cps = [json.loads(c) for c in chain.checkpoints.read_bytes().splitlines()]
    cps[-1]["reason"] = "incident"  # signed field changed, signature kept
    _rewrite(chain.checkpoints, [canonical(c) for c in cps])
    assert "bad_signature" in _codes(home)


def test_replaced_key_file_fails(chain: RecorderPaths, home: Path) -> None:
    chain_id = chain.chain_id.read_text().strip()
    attacker = SigningKey.generate()
    entry = make_key_entry(chain_id, attacker, attacker, "2026-12-21T10:00:00.000Z")
    _rewrite(chain.keys, [canonical(entry)])
    codes = _codes(home)
    assert "untrusted_key" in codes


def test_pin_catches_replaced_key_path(chain: RecorderPaths, home: Path) -> None:
    real = json.loads(chain.keys.read_bytes().splitlines()[0])["key_id"]
    assert verify_local(home, pins=[real]).status == "pass"
    assert "untrusted_key" in _codes(home, pins=["ed25519:0000000000000000"])


def test_edited_key_entry_fails(chain: RecorderPaths, home: Path) -> None:
    entry = json.loads(chain.keys.read_bytes().splitlines()[0])
    entry["created_at"] = "2020-01-01T00:00:00.000Z"
    _rewrite(chain.keys, [canonical(entry)])
    assert "bad_key" in _codes(home)


def test_retired_key_cannot_sign_after_rotation(
    home: Path, store: FileKeyStore, clock: Clock
) -> None:
    rec = Recorder.create(home, store, clock=clock)
    old_seed = store.get(f"recorder-signing.{rec.chain_id}.{rec.key_id.replace(':', '-')}")
    assert old_seed is not None
    rec.rotate_key()
    rec.append("heartbeat")
    rec.close()
    paths = RecorderPaths(home)
    cps = [json.loads(c) for c in paths.checkpoints.read_bytes().splitlines()]
    old = SigningKey.from_seed(old_seed)
    cps[-1]["key_id"] = old.key_id
    cps[-1]["sig"] = old.sign(checkpoint_signing_input(cps[-1]))
    _rewrite(paths.checkpoints, [canonical(c) for c in cps])
    assert "retired_key" in _codes(home)


def test_unsigned_tail_is_a_gap(recorder: Recorder, home: Path) -> None:
    write_run(recorder)
    recorder.append("heartbeat")
    recorder.append("heartbeat")
    report = verify_local(home)
    assert report.status == "pass_with_gaps"
    assert report.exit_code == 6
    assert any(f.code == "unsigned_tail" for f in report.findings)


def test_stale_checkpoint_is_a_gap(recorder: Recorder, home: Path, clock: Clock) -> None:
    recorder.checkpoint("state_change")
    later = clock.now + timedelta(minutes=6)
    report = verify_local(home, now=later, daemon_running=True)
    assert any(f.code == "stale_checkpoint" for f in report.findings)
    assert verify_local(home, now=later, daemon_running=False).status == "pass"


def test_recorded_gaps_are_listed(recorder: Recorder, home: Path) -> None:
    recorder.append("heartbeat.gap", attrs={"krewkal.latency_us": 9_000_000})
    recorder.checkpoint("incident")
    report = verify_local(home)
    assert report.status == "pass_with_gaps"
    assert [f.code for f in report.findings if f.severity == "gap"] == ["heartbeat.gap"]


def test_deleting_the_last_record_fails(chain: RecorderPaths, home: Path) -> None:
    # ADR 0028: the wedding gauntlet deleted the last record (the checkpoint marker) and
    # verify said pass_with_gaps. A chain that ends at a checkpoint now fails.
    lines = chain.records.read_bytes().splitlines()
    _rewrite(chain.records, lines[:-1])
    report = verify_local(home)
    assert report.status == "fail"
    assert report.exit_code == 1
    assert "checkpoint_record_missing" in _codes(home)


def test_reopening_completes_an_interrupted_checkpoint(
    chain: RecorderPaths, home: Path, store: FileKeyStore, clock: Clock
) -> None:
    # A crash between the checkpoint and its record leaves the same files as a deleted
    # last record. The next open writes the missing record, so the chain passes again.
    lines = chain.records.read_bytes().splitlines()
    _rewrite(chain.records, lines[:-1])
    assert verify_local(home).status == "fail"
    rec = Recorder.open(home, store, clock=clock)
    rec.close()
    report = verify_local(home)
    assert report.status == "pass", report.findings
    types = [json.loads(line)["type"] for line in chain.records.read_bytes().splitlines()]
    assert types[len(lines) - 1 : len(lines) + 1] == ["checkpoint", "daemon.started"]


def test_cutting_unsigned_records_is_not_detectable(
    home: Path, store: FileKeyStore, clock: Clock
) -> None:
    # The documented limit: records after the last checkpoint are not signed yet, so
    # cutting them leaves a chain that still verifies. Only an anchor or a copy shows it.
    rec = Recorder.create(home, store, clock=clock)
    write_run(rec, decisions=3)
    rec.checkpoint("state_change")
    rec.append("heartbeat")
    rec.append("heartbeat")
    lines = RecorderPaths(home).records.read_bytes().splitlines()
    _rewrite(RecorderPaths(home).records, lines[:-2])
    assert verify_local(home).status == "pass"


def test_foreign_record_fails(chain: RecorderPaths, home: Path) -> None:
    lines = chain.records.read_bytes().splitlines()
    value = json.loads(lines[2])
    value["chain_id"] = "chn_01JF8YZZ0A1B2C3D4E5F6G7H8Z"
    value["hash"] = record_hash(value)
    lines[2] = canonical(value)
    _rewrite(chain.records, lines)
    assert "wrong_chain" in _codes(home)


def test_garbage_lines_fail(chain: RecorderPaths, home: Path) -> None:
    lines = chain.records.read_bytes().splitlines()
    lines.insert(3, b"not json")
    _rewrite(chain.records, lines)
    assert "bad_record" in _codes(home)
    _rewrite(chain.checkpoints, [b'{"seq": 1.5}'])
    assert "bad_checkpoint" in _codes(home)
    _rewrite(chain.keys, [])
    assert "bad_key" in _codes(home)


def test_empty_chain_reports_info(tmp_path: Path) -> None:
    directory = tmp_path / "empty"
    directory.mkdir()
    entry = make_key_entry(
        "chn_01JF8YZZ0A1B2C3D4E5F6G7H8J",
        key := SigningKey.generate(),
        key,
        "2026-12-21T10:00:00.000Z",
    )
    (directory / "keys.jsonl").write_bytes(canonical(entry) + b"\n")
    report = verify_chain(local_chain_data(directory))
    assert report.status == "pass"
    assert report.chain_id == "chn_01JF8YZZ0A1B2C3D4E5F6G7H8J"
    assert [f.code for f in report.findings] == ["empty_chain"]


def test_report_json_shape(chain: RecorderPaths, home: Path) -> None:
    lines = chain.records.read_bytes().splitlines()
    _rewrite(chain.records, lines[:-3])
    body = verify_local(home).to_json()
    assert body["status"] == "fail"
    assert {"severity", "code", "message"} <= set(body["findings"][0])
    assert json.dumps(body).isascii()
    assert RUN_A  # the fixture wrote this run
