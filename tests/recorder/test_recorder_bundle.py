"""Incident bundles: export, determinism, scrub presets, signed manifest, tamper cases."""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path
from typing import Any

import pytest

from krewkal.recorder import (
    ContentItem,
    ExportInputs,
    Recorder,
    content_hash,
    verify_bundle,
)
from krewkal.recorder.canonical import canonical, sha256_bytes
from krewkal.recorder.scrub import scrub_run_object, scrub_text
from tests.recorder.recorder_helpers import AGENT, RUN_A, RUN_B, Clock, write_run

POST_ID = "post_01JF8Z0A1B2C3D4E5F6G7H8J9K"
LESSON_ID = "les_01JF8Z0A1B2C3D4E5F6G7H8J9K"
TASK = b"---\ntool: claude_code\n---\n# Task\nFix the flaky test.\n"
# A fake access key id, built at run time so secret scanners do not flag this file.
FAKE_KEY = "AKIA" + "ABCDEFGHIJKLMNOP"
POST = {
    "subject": "status",
    "body": f"Ping dev@example.com, key {FAKE_KEY}, see /Users/dev/notes.txt",
    "attachments": [],
}
LESSON = {"title": "flaky", "sections": {"key_facts": ["retry the fixture"]}}
RUN_OBJ = {"run_id": RUN_A, "workspace": "/Users/dev/project", "started_by": {"os_user": "dev"}}


def _seed(rec: Recorder) -> None:
    rec.append(
        "run.started",
        actor={"kind": "person", "os_user": "dev"},
        attrs={"krewkal.task.sha256": sha256_bytes(TASK)},
        run_id=RUN_A,
    )
    write_run(rec, run_id=RUN_B, decisions=2)
    rec.append(
        "post.created",
        actor=AGENT,
        attrs={"krewkal.post.id": POST_ID, "krewkal.content_sha256": content_hash(POST)},
        run_id=RUN_A,
    )
    rec.append(
        "lesson.kept",
        actor=AGENT,
        attrs={"krewkal.lesson.id": LESSON_ID, "krewkal.content_sha256": content_hash(LESSON)},
        run_id=RUN_A,
    )


def _inputs(**overrides: Any) -> ExportInputs:
    fields: dict[str, Any] = {
        "run": RUN_OBJ,
        "policy": {"schema": "krewkal.policy/1", "rules": []},
        "task_md": TASK,
        "posts": [ContentItem("post", POST_ID, content_hash(POST), POST)],
        "lessons": [ContentItem("lesson", LESSON_ID, content_hash(LESSON), LESSON)],
        "created_by": "dev",
    }
    fields.update(overrides)
    return ExportInputs(**fields)


@pytest.fixture
def seeded(recorder: Recorder) -> Recorder:
    _seed(recorder)
    return recorder


def _entries(data: bytes) -> dict[str, bytes]:
    out = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
        for member in tar:
            handle = tar.extractfile(member)
            assert handle is not None
            out[member.name] = handle.read()
    return out


def _tar(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_export_and_verify(seeded: Recorder, tmp_path: Path) -> None:
    out = tmp_path / "incident.tar"
    result = seeded.export(RUN_A, out, _inputs())
    assert result.path == out
    assert out.stat().st_mode & 0o777 == 0o600
    report = verify_bundle(out, pins=[seeded.key_id])
    assert report.status == "pass", report.to_json()
    entries = _entries(out.read_bytes())
    names = list(entries)
    assert names == sorted(names, key=str.encode)
    assert "content/posts.jsonl" in names
    manifest = json.loads(entries["manifest.json"])
    assert manifest["record_range"] == {"from_seq": result.from_seq, "to_seq": result.to_seq}
    assert manifest["scrub"] == "standard"
    records = [json.loads(x) for x in entries["records.jsonl"].splitlines()]
    assert records[0]["run_id"] == RUN_A
    assert any(r.get("run_id") == RUN_B for r in records)  # other runs in range stay
    with tarfile.open(out) as tar:
        for member in tar:
            assert (member.mtime, member.uid, member.gid, member.mode) == (0, 0, 0, 0o644)


def test_export_writes_its_record(seeded: Recorder, tmp_path: Path) -> None:
    result = seeded.export(RUN_A, tmp_path / "b.tar", _inputs())
    path = seeded.paths.records
    last = json.loads(path.read_text().splitlines()[-1])
    assert last["type"] == "export.created"
    assert last["attrs"]["krewkal.bundle.id"] == result.bundle_id
    assert last["attrs"]["krewkal.bundle.sha256"] == result.manifest_sha256


def test_exports_are_deterministic(seeded: Recorder, tmp_path: Path) -> None:
    first = seeded.export(RUN_A, tmp_path / "1.tar", _inputs())
    second = seeded.export(RUN_A, tmp_path / "2.tar", _inputs())
    a, b = (_entries(r.path.read_bytes()) for r in (first, second))
    volatile = {"bundle_id", "created_at"}
    ma, mb = (json.loads(x["manifest.json"]) for x in (a, b))
    # The second export adds checkpoint records, so the range may grow; compare like for like.
    assert {k: v for k, v in ma.items() if k not in volatile | {"files", "record_range"}} == {
        k: v for k, v in mb.items() if k not in volatile | {"files", "record_range"}
    }
    for name in ("run.json", "policy.json", "task.md", "content/posts.jsonl", "VERIFY.txt"):
        assert a[name] == b[name]


def test_same_state_gives_same_bytes(tmp_path: Path, clock: Clock) -> None:
    """Two recorders with identical chains produce identical bundles apart from the header."""
    from krewkal.recorder.bundle import ChainSlice, build_bundle
    from krewkal.recorder.keys import SigningKey

    key = SigningKey.from_seed(bytes(range(32)))
    chain = ChainSlice("chn_01JF8YZZ0A1B2C3D4E5F6G7H8J", RUN_A, 0, 0, [b"r"], [b"c"], [b"k"], [])
    header = ("bdl_01JF8Z0A1B2C3D4E5F6G7H8J9K", "2026-12-21T10:00:00.000Z")
    one, _ = build_bundle(chain, _inputs(), "standard", key, header)
    two, _ = build_bundle(chain, _inputs(), "standard", key, header)
    assert one == two


def test_standard_scrub(seeded: Recorder, tmp_path: Path) -> None:
    out = tmp_path / "s.tar"
    seeded.export(RUN_A, out, _inputs())
    entries = _entries(out.read_bytes())
    post = json.loads(entries["content/posts.jsonl"].splitlines()[0])
    body = post["content"]["body"]
    assert "dev@example.com" not in body
    assert "AKIA" not in body
    assert "/Users/dev" not in body
    assert post["scrubbed"] is True
    assert post["content_sha256"] == content_hash(POST)
    lesson = json.loads(entries["content/lessons.jsonl"].splitlines()[0])
    assert lesson["scrubbed"] is False
    run = json.loads(entries["run.json"])
    assert "/Users/dev" not in json.dumps(run)
    assert "os_user" not in json.dumps(run)
    assert verify_bundle(out).status == "pass"


def test_strict_scrub_leaves_content_out(seeded: Recorder, tmp_path: Path) -> None:
    out = tmp_path / "strict.tar"
    seeded.export(RUN_A, out, _inputs(), scrub="strict")
    entries = _entries(out.read_bytes())
    assert not any(name.startswith("content/") for name in entries)
    assert verify_bundle(out).status == "pass"


def test_none_scrub_keeps_content(seeded: Recorder, tmp_path: Path) -> None:
    out = tmp_path / "none.tar"
    seeded.export(RUN_A, out, _inputs(), scrub="none")
    entries = _entries(out.read_bytes())
    post = json.loads(entries["content/posts.jsonl"].splitlines()[0])
    assert post["content"] == POST
    assert json.loads(entries["run.json"]) == RUN_OBJ
    assert verify_bundle(out).status == "pass"


def test_export_errors(seeded: Recorder, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no records"):
        seeded.export("run_01JF8Z0A1B2C3D4E5F6G7H8J9Z", tmp_path / "x.tar", _inputs())
    with pytest.raises(ValueError, match="scrub"):
        seeded.export(RUN_A, tmp_path / "x.tar", _inputs(), scrub="light")  # type: ignore[arg-type]


@pytest.fixture
def bundle(seeded: Recorder, tmp_path: Path) -> dict[str, bytes]:
    out = tmp_path / "b.tar"
    seeded.export(RUN_A, out, _inputs(), scrub="none")
    return _entries(out.read_bytes())


def _codes(entries: dict[str, bytes]) -> set[str]:
    return {f.code for f in verify_bundle(_tar(entries)).findings if f.severity == "fail"}


def test_tampered_entry_fails(bundle: dict[str, bytes]) -> None:
    bundle["run.json"] = bundle["run.json"].replace(b"dev", b"bob")
    assert "bad_bundle" in _codes(bundle)


def test_tampered_record_with_fixed_manifest_fails_signature(bundle: dict[str, bytes]) -> None:
    lines = bundle["records.jsonl"].splitlines()
    lines[1] = lines[1].replace(b"krewkal", b"krewkaI", 1)
    bundle["records.jsonl"] = b"".join(x + b"\n" for x in lines)
    manifest = json.loads(bundle["manifest.json"])
    for item in manifest["files"]:
        if item["path"] == "records.jsonl":
            item["sha256"] = sha256_bytes(bundle["records.jsonl"])
            item["bytes"] = len(bundle["records.jsonl"])
    bundle["manifest.json"] = canonical(manifest) + b"\n"
    codes = _codes(bundle)
    assert "bad_signature" in codes
    assert codes & {"bad_record", "hash_mismatch"}


def test_extra_and_missing_entries_fail(bundle: dict[str, bytes]) -> None:
    extra = dict(bundle)
    extra["notes.txt"] = b"hi"
    assert "bad_bundle" in _codes(extra)
    missing = dict(bundle)
    del missing["keys.jsonl"]
    assert "bad_bundle" in _codes(missing)


def test_path_traversal_entry_is_refused(bundle: dict[str, bytes]) -> None:
    bundle["../../evil.sh"] = b"rm -rf /"
    report = verify_bundle(_tar(bundle))
    assert report.status == "fail"
    assert any("unexpected entry" in f.message for f in report.findings)


def test_symlink_entry_is_refused(bundle: dict[str, bytes]) -> None:
    buf = io.BytesIO(_tar(bundle))
    buf.seek(0, io.SEEK_END)
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name, data in bundle.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo("task.md")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        tar.addfile(link)
    report = verify_bundle(raw.getvalue())
    assert any("not a regular file" in f.message for f in report.findings)


def test_changed_content_fails(bundle: dict[str, bytes]) -> None:
    lines = bundle["content/posts.jsonl"].splitlines()
    post = json.loads(lines[0])
    post["content"]["body"] = "nothing to see"
    bundle["content/posts.jsonl"] = canonical(post) + b"\n"
    from krewkal.recorder.bundle import read_bundle
    from krewkal.recorder.verify import verify_chain

    chain, _, _, _ = read_bundle(_tar(bundle))
    codes = {f.code for f in verify_chain(chain).findings}
    assert "content_mismatch" in codes


def test_changed_task_file_fails(bundle: dict[str, bytes]) -> None:
    from krewkal.recorder.bundle import read_bundle
    from krewkal.recorder.verify import verify_chain

    bundle["task.md"] = TASK + b"extra\n"
    chain, _, _, _ = read_bundle(_tar(bundle))
    assert "content_mismatch" in {f.code for f in verify_chain(chain).findings}


def test_not_a_tar_fails(tmp_path: Path) -> None:
    path = tmp_path / "junk.tar"
    path.write_bytes(b"not a tar at all" * 100)
    report = verify_bundle(path)
    assert report.status == "fail"
    assert report.findings[0].code == "bad_bundle"


def test_wrong_pin_fails(seeded: Recorder, tmp_path: Path) -> None:
    out = tmp_path / "p.tar"
    seeded.export(RUN_A, out, _inputs())
    report = verify_bundle(out, pins=["ed25519:0123456789abcdef"])
    assert "untrusted_key" in {f.code for f in report.findings}


def test_bundle_after_rotation_verifies(seeded: Recorder, tmp_path: Path) -> None:
    seeded.rotate_key()
    seeded.append("heartbeat", run_id=RUN_A)
    out = tmp_path / "r.tar"
    seeded.export(RUN_A, out, _inputs())
    report = verify_bundle(out)
    assert report.status == "pass", report.to_json()
    assert len(report.key_ids) == 2


def test_scrub_text_rules() -> None:
    assert scrub_text("mail a.b@corp.example.org now") == "mail [scrubbed:email] now"
    assert scrub_text("token=abc123") == "token=[scrubbed:secret]"
    assert scrub_text("ghp_" + "a" * 36) == "[scrubbed:secret]"
    assert scrub_text("see ~/x/y") == "see [scrubbed:home_path]"
    assert scrub_text("Zm9vYmFyYmF6cXV4cXV1eDEyMzQ1") == "[scrubbed:token]"
    key = "-----BEGIN RSA PRIVATE KEY-----\nMIIx\n-----END RSA PRIVATE KEY-----"
    assert scrub_text(key) == "[scrubbed:private_key]"
    assert scrub_text("plain words stay") == "plain words stay"
    run = scrub_run_object({"a": "/abs/path", "b": "rel/path", "x.os_user": "dev"}, "strict")
    assert run["a"].startswith("[path:")
    assert run["b"] == "rel/path"
    assert "x.os_user" not in run
