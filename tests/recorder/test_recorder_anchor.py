"""Anchoring signed checkpoints to a separate git remote (a local bare repository here)."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from krewkal.recorder import (
    AnchorConfig,
    AnchorError,
    FileKeyStore,
    GitAnchor,
    Recorder,
    RecorderPaths,
    verify_local,
)
from krewkal.recorder.anchor import AnchorConflictError, anchor_path
from krewkal.recorder.canonical import canonical
from krewkal.recorder.hashing import checkpoint_hash, checkpoint_signing_input, record_hash
from krewkal.recorder.keys import SigningKey
from krewkal.recorder.recorder import signing_account
from tests.recorder.recorder_helpers import GIT, Clock, write_run

AnchorFactory = Callable[[], GitAnchor]


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        [GIT, "-C", str(repo), *args], capture_output=True, text=True, check=True
    )
    return result.stdout


def test_config_validation() -> None:
    with pytest.raises(ValueError, match="remote"):
        AnchorConfig(remote="--upload-pack=evil", branch="anchors/a")
    for branch in ("../x", "-x", "a..b", "x.lock", "x/", "a//b", "bad branch"):
        with pytest.raises(ValueError, match="branch"):
            AnchorConfig(remote="/tmp/r.git", branch=branch)  # noqa: S108


def test_state_change_checkpoint_is_pushed(
    home: Path, store: FileKeyStore, clock: Clock, make_anchor: AnchorFactory, bare_remote: Path
) -> None:
    rec = Recorder.create(home, store, clock=clock, anchor=make_anchor())
    write_run(rec)
    assert rec.anchor_due()
    result = rec.push_anchors()
    assert result is not None
    assert result.ok
    assert result.commit is not None
    tree = _git(bare_remote, "ls-tree", "-r", "--name-only", "anchors/host-01")
    seqs = result.seqs
    for seq in seqs:
        assert anchor_path(rec.chain_id, seq) in tree
    assert f"anchors/{rec.chain_id}/keys.jsonl" in tree
    pushed = _git(bare_remote, "show", f"anchors/host-01:{anchor_path(rec.chain_id, seqs[-1])}")
    local = [
        line
        for line in RecorderPaths(home).checkpoints.read_text().splitlines()
        if json.loads(line)["seq"] == seqs[-1]
    ]
    assert pushed.rstrip("\n") == local[0]
    status = rec.anchor_status()
    assert status["last_anchor_seq"] == seqs[-1]
    assert not rec.anchor_due()
    assert rec.push_anchors() is None
    records = [json.loads(x) for x in RecorderPaths(home).records.read_text().splitlines()]
    assert records[-1]["type"] == "anchor.pushed"
    assert records[-1]["attrs"]["krewkal.anchor.commit"] == result.commit
    rec.close()


def test_pushes_only_append(
    home: Path, store: FileKeyStore, clock: Clock, make_anchor: AnchorFactory, bare_remote: Path
) -> None:
    rec = Recorder.create(home, store, clock=clock, anchor=make_anchor())
    first = rec.push_anchors(force=True)
    assert first is not None
    assert first.commit is not None
    write_run(rec)
    second = rec.push_anchors()
    assert second is not None
    assert second.commit is not None
    log = _git(bare_remote, "rev-list", "anchors/host-01").split()
    assert log[-1] == first.commit
    assert log[0] == second.commit
    rec.close()


def test_anchor_refuses_to_replace_anchored_bytes(
    make_anchor: AnchorFactory, bare_remote: Path
) -> None:
    anchor = make_anchor()
    chain_id = "chn_01JF8YZZ0A1B2C3D4E5F6G7H8J"
    anchor.push(chain_id, [(3, b'{"a":1}')], b"k1\n")
    assert anchor.push(chain_id, [(3, b'{"a":1}')], b"k1\n")  # same bytes: no-op
    with pytest.raises(AnchorConflictError):
        anchor.push(chain_id, [(3, b'{"a":2}')], b"k1\n")
    with pytest.raises(AnchorConflictError, match="prefix"):
        anchor.push(chain_id, [(4, b'{"a":3}')], b"other\n")


def test_failed_push_is_recorded_and_backs_off(
    home: Path, store: FileKeyStore, clock: Clock, tmp_path: Path
) -> None:
    config = AnchorConfig(remote=str(tmp_path / "missing.git"), branch="anchors/host-01")
    anchor = GitAnchor(config, tmp_path / "scratch")
    rec = Recorder.create(home, store, clock=clock, anchor=anchor)
    rec.checkpoint("incident")
    result = rec.push_anchors()
    assert result is not None
    assert not result.ok
    records = [json.loads(x) for x in RecorderPaths(home).records.read_text().splitlines()]
    assert records[-1]["type"] == "anchor.failed"
    assert not rec.anchor_due()  # backing off
    clock.advance(31)
    assert rec.anchor_due()
    rec.close()


def test_interval_anchor_while_run_active(
    home: Path, store: FileKeyStore, clock: Clock, make_anchor: AnchorFactory
) -> None:
    rec = Recorder.create(home, store, clock=clock, anchor=make_anchor())
    result = rec.push_anchors()
    assert result is not None
    assert result.ok
    rec.append("heartbeat")
    clock.advance(61)
    rec.tick(run_active=True)
    assert not rec.anchor_due()  # anchored less than 15 minutes ago
    clock.advance(15 * 60)
    rec.append("heartbeat")
    clock.advance(61)
    rec.tick(run_active=True)
    assert rec.anchor_due()
    rec.close()


def test_verify_with_anchor_passes_and_catches_truncation(
    home: Path, store: FileKeyStore, clock: Clock, make_anchor: AnchorFactory
) -> None:
    """recorder.md section 8: truncate, re-sign with the local key, then fail at the anchor."""
    rec = Recorder.create(home, store, clock=clock, anchor=make_anchor())
    write_run(rec, decisions=12)
    pushed = rec.push_anchors()
    assert pushed is not None
    assert pushed.ok
    chain_id, key_id = rec.chain_id, rec.key_id
    rec.close()
    report = verify_local(home, anchor=make_anchor())
    assert report.status == "pass", report.to_json()
    assert any(f.code == "anchored" for f in report.findings)

    seed = store.get(signing_account(chain_id, key_id))
    assert seed is not None
    key = SigningKey.from_seed(seed)
    paths = RecorderPaths(home)
    records = paths.records.read_bytes().splitlines()[:-12]
    head = json.loads(records[-1])
    cps = [json.loads(c) for c in paths.checkpoints.read_bytes().splitlines()]
    kept = [c for c in cps if c["seq"] < head["seq"]]
    forged = {
        "schema": "krewkal.checkpoint/1",
        "chain_id": chain_id,
        "seq": head["seq"],
        "head_hash": head["hash"],
        "ts": head["ts"],
        "key_id": key.key_id,
        "prev_checkpoint": checkpoint_hash(kept[-1]),
        "reason": "shutdown",
    }
    forged["sig"] = key.sign(checkpoint_signing_input(forged))
    marker = {
        "schema": "krewkal.record/1",
        "chain_id": chain_id,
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
    paths.records.write_bytes(b"".join(r + b"\n" for r in [*records, canonical(marker)]))
    paths.checkpoints.write_bytes(b"".join(canonical(c) + b"\n" for c in [*kept, forged]))

    assert verify_local(home).status == "pass"  # offline steps cannot see it
    codes = {f.code for f in verify_local(home, anchor=make_anchor()).findings}
    assert "truncated" in codes


def test_verify_catches_rewritten_anchor_history(
    home: Path, store: FileKeyStore, clock: Clock, make_anchor: AnchorFactory, tmp_path: Path
) -> None:
    rec = Recorder.create(home, store, clock=clock, anchor=make_anchor())
    first = rec.push_anchors(force=True)
    assert first is not None
    assert first.ok
    chain_id = rec.chain_id
    rec.close()
    # Someone with push rights adds a commit that changes an anchored checkpoint.
    work = tmp_path / "attacker"
    remote = make_anchor().config.remote
    subprocess.run(
        [GIT, "clone", "--quiet", "-b", "anchors/host-01", remote, str(work)], check=True
    )
    target = work / anchor_path(chain_id, first.seqs[0])
    target.write_text(target.read_text().replace("state_change", "interval"))
    _git(work, "-c", "user.name=x", "-c", "user.email=x@x.invalid", "commit", "-qam", "edit")
    _git(work, "push", "-q", "origin", "anchors/host-01")
    codes = {f.code for f in verify_local(home, anchor=make_anchor()).findings}
    assert "anchor_rewritten" in codes
    assert "anchor_mismatch" in codes


def test_verify_without_anchor_content_is_a_gap(
    recorder: Recorder, home: Path, make_anchor: AnchorFactory
) -> None:
    report = verify_local(home, anchor=make_anchor())
    assert [f.code for f in report.findings] == ["no_anchor"]


def test_unreachable_anchor_fails_verify(recorder: Recorder, home: Path, tmp_path: Path) -> None:
    config = AnchorConfig(remote=str(tmp_path / "nowhere.git"), branch="anchors/host-01")
    report = verify_local(home, anchor=GitAnchor(config, tmp_path / "scratch"))
    assert "anchor_unreachable" in {f.code for f in report.findings}


def test_anchor_error_type() -> None:
    assert issubclass(AnchorConflictError, AnchorError)
