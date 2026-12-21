"""Incident bundles: build a deterministic signed tar, read one safely, verify it.

Implements docs/contracts/recorder.md section 6 and step 2 of section 7.

A bundle is an uncompressed POSIX ustar archive. Entries are sorted by the bytes of their
paths and carry mtime 0, uid and gid 0 and mode 0644, so the same inputs give the same
bytes apart from ``bundle_id``, ``created_at`` and the signature.

Reading never extracts to disk. The reader accepts only regular files with known names,
enforces size and entry limits, and reports extra, missing or duplicate entries.
"""

from __future__ import annotations

import io
import tarfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

from krewkal.recorder.anchor import AnchorView
from krewkal.recorder.canonical import BUNDLE_PREFIX, canonical, sha256_bytes
from krewkal.recorder.files import parse_line
from krewkal.recorder.keys import SigningKey, resolve_key_path, signature_ok
from krewkal.recorder.scrub import ScrubPreset, scrub_run_object, scrub_value
from krewkal.recorder.validate import manifest_errors
from krewkal.recorder.verify import ChainData, VerifyReport, parse_content_lines, verify_chain

__all__ = [
    "MAX_BUNDLE_BYTES",
    "BundleError",
    "ChainSlice",
    "ContentItem",
    "ExportInputs",
    "build_bundle",
    "read_bundle",
    "verify_bundle",
]

MAX_BUNDLE_BYTES: Final = 512 * 1024 * 1024
MAX_ENTRIES: Final = 64
_REQUIRED: Final = ("records.jsonl", "checkpoints.jsonl", "keys.jsonl")
_KNOWN: Final = frozenset(
    {
        *_REQUIRED,
        "anchors.jsonl",
        "run.json",
        "policy.json",
        "task.md",
        "content/posts.jsonl",
        "content/lessons.jsonl",
        "VERIFY.txt",
    }
)
_SIGNED: Final = frozenset({"manifest.json", "manifest.sig"})

VERIFY_TEXT: Final = """This is a KrewKal incident bundle.

To check it offline, run:

    krewkal verify <this-file>

Add --pin <key_id> with a key id you obtained separately to make sure the bundle was
signed by a key you trust. Add --anchors to compare it with the anchor remote.

Exit codes: 0 pass, 1 fail, 6 pass with gaps.
"""


class BundleError(ValueError):
    """The bundle could not be read at all."""


@dataclass(frozen=True)
class ContentItem:
    """A post or lesson the board hands to an export, with its stored content hash."""

    kind: Literal["post", "lesson"]
    item_id: str
    content_sha256: str
    content: Any


def _tar(files: Mapping[str, bytes]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name in sorted(files, key=lambda n: n.encode("utf-8")):
            data = files[name]
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mtime = 0
            info.mode = 0o644
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            info.type = tarfile.REGTYPE
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


def _jsonl(lines: Sequence[bytes]) -> bytes:
    return b"".join(line + b"\n" for line in lines)


def _content_lines(kind: str, items: Sequence[ContentItem], preset: ScrubPreset) -> bytes:
    lines = []
    for item in sorted(items, key=lambda i: i.item_id):
        content = item.content
        scrubbed = False
        if preset == "standard":
            cleaned = scrub_value(content)
            scrubbed = cleaned != content
            content = cleaned
        lines.append(
            canonical(
                {
                    "kind": kind,
                    "id": item.item_id,
                    "content_sha256": item.content_sha256,
                    "scrubbed": scrubbed,
                    "content": content,
                }
            )
        )
    return _jsonl(lines)


@dataclass(frozen=True)
class ExportInputs:
    """What the daemon hands to an export besides the chain: the run and its content."""

    run: Mapping[str, Any]
    policy: Mapping[str, Any] | None = None
    task_md: bytes | None = None
    posts: Sequence[ContentItem] = ()
    lessons: Sequence[ContentItem] = ()
    created_by: str = "daemon"


@dataclass(frozen=True)
class ChainSlice:
    """The chain lines that go into one bundle, without line endings."""

    chain_id: str
    run_id: str
    from_seq: int
    to_seq: int
    records: Sequence[bytes]
    checkpoints: Sequence[bytes]
    keys: Sequence[bytes]
    anchors: Sequence[bytes]


def build_bundle(
    chain: ChainSlice,
    inputs: ExportInputs,
    scrub: ScrubPreset,
    signer: SigningKey,
    header: tuple[str, str],
) -> tuple[bytes, dict[str, Any]]:
    """Return the bundle bytes and its manifest. ``header`` is (bundle_id, created_at)."""
    files: dict[str, bytes] = {
        "records.jsonl": _jsonl(chain.records),
        "checkpoints.jsonl": _jsonl(chain.checkpoints),
        "keys.jsonl": _jsonl(chain.keys),
        "anchors.jsonl": _jsonl(chain.anchors),
        "run.json": canonical(scrub_run_object(inputs.run, scrub)) + b"\n",
        "VERIFY.txt": VERIFY_TEXT.encode("ascii"),
    }
    if inputs.policy is not None:
        files["policy.json"] = canonical(dict(inputs.policy)) + b"\n"
    if inputs.task_md is not None:
        files["task.md"] = inputs.task_md
    if scrub != "strict":
        files["content/posts.jsonl"] = _content_lines("post", inputs.posts, scrub)
        files["content/lessons.jsonl"] = _content_lines("lesson", inputs.lessons, scrub)
    bundle_id, created_at = header
    manifest: dict[str, Any] = {
        "schema": "krewkal.bundle/1",
        "bundle_id": bundle_id,
        "created_at": created_at,
        "created_by": inputs.created_by[:64],
        "chain_id": chain.chain_id,
        "run_id": chain.run_id,
        "record_range": {"from_seq": chain.from_seq, "to_seq": chain.to_seq},
        "scrub": scrub,
        "files": [
            {"path": name, "sha256": sha256_bytes(data), "bytes": len(data)}
            for name, data in sorted(files.items(), key=lambda kv: kv[0].encode("utf-8"))
        ],
        "key_id": signer.key_id,
        "encryption": "none",
    }
    errors = manifest_errors(manifest)
    if errors:
        raise ValueError(f"manifest is malformed: {errors}")
    files["manifest.json"] = canonical(manifest) + b"\n"
    files["manifest.sig"] = signer.sign(BUNDLE_PREFIX + canonical(manifest)).encode() + b"\n"
    return _tar(files), manifest


@dataclass
class _Read:
    entries: dict[str, bytes]
    problems: list[str]


def _read_entries(data: bytes) -> _Read:
    entries: dict[str, bytes] = {}
    problems: list[str] = []
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
            for count, member in enumerate(tar):
                if count >= MAX_ENTRIES:
                    problems.append(f"more than {MAX_ENTRIES} entries")
                    break
                name = member.name
                if not member.isreg():
                    problems.append(f"entry {name!r} is not a regular file")
                    continue
                if name not in _KNOWN and name not in _SIGNED:
                    problems.append(f"unexpected entry {name!r}")
                    continue
                if name in entries:
                    problems.append(f"duplicate entry {name!r}")
                    continue
                handle = tar.extractfile(member)
                if handle is None:  # pragma: no cover - regular files always have data
                    problems.append(f"entry {name!r} has no data")
                    continue
                entries[name] = handle.read()
    except (tarfile.TarError, EOFError) as exc:
        raise BundleError(f"not a readable tar archive: {exc}") from exc
    return _Read(entries, problems)


def _manifest(entries: Mapping[str, bytes], problems: list[str]) -> dict[str, Any] | None:
    """Parse manifest.json and compare it with the entries; append problems found."""
    raw = entries.get("manifest.json", b"")
    try:
        value = parse_line(raw.rstrip(b"\n"))
    except (ValueError, UnicodeDecodeError):
        problems.append("manifest.json is missing or not valid JSON")
        return None
    errors = manifest_errors(value)
    if errors:
        problems.append(f"manifest.json: {'; '.join(errors)}")
        return None
    if canonical(value) + b"\n" != raw:
        problems.append("manifest.json is not in canonical form")
    listed = {f["path"]: f for f in value["files"]}
    for name, item in listed.items():
        blob = entries.get(name)
        if blob is None:
            problems.append(f"{name} is listed in the manifest but missing")
        elif len(blob) != item["bytes"] or sha256_bytes(blob) != item["sha256"]:
            problems.append(f"{name} does not match the manifest")
    for name in sorted(set(entries) - set(listed) - _SIGNED):
        problems.append(f"{name} is in the bundle but not in the manifest")
    return dict(value)


def read_bundle(source: Path | bytes) -> tuple[ChainData, dict[str, Any] | None, str, list[str]]:
    """Read a bundle without extracting it.

    Returns the chain data, the parsed manifest (None if unreadable), the signature text
    and a list of structural problems (each one a verify failure).
    """
    if isinstance(source, Path):
        size = source.stat().st_size
        if size > MAX_BUNDLE_BYTES:
            raise BundleError(f"bundle is larger than {MAX_BUNDLE_BYTES} bytes")
        data = source.read_bytes()
    else:
        data = source
    read = _read_entries(data)
    entries, problems = read.entries, read.problems
    manifest = _manifest(entries, problems)
    sig = entries.get("manifest.sig", b"").decode("ascii", errors="replace").strip()
    for name in _REQUIRED:
        if name not in entries:
            problems.append(f"{name} is missing")

    def lines(name: str) -> list[bytes]:
        raw = entries.get(name, b"")
        parts = raw.split(b"\n")
        if parts and parts[-1] == b"":
            parts.pop()
        return parts

    content = []
    for kind in ("post", "lesson"):
        parsed, issues = parse_content_lines(kind, lines(f"content/{kind}s.jsonl"))
        content.extend(parsed)
        problems.extend(issues)
    rng = manifest["record_range"] if manifest else {}
    chain = ChainData(
        chain_id=manifest["chain_id"] if manifest else None,
        records=lines("records.jsonl"),
        checkpoints=lines("checkpoints.jsonl"),
        keys=lines("keys.jsonl"),
        anchors=lines("anchors.jsonl"),
        bundle=True,
        run_id=manifest["run_id"] if manifest else None,
        from_seq=rng.get("from_seq"),
        to_seq=rng.get("to_seq"),
        content=content,
        task_bytes=entries.get("task.md"),
    )
    return chain, manifest, sig, problems


def verify_bundle(
    source: Path | bytes,
    *,
    pins: Sequence[str] = (),
    anchor_view: AnchorView | None = None,
) -> VerifyReport:
    """Verify an incident bundle offline (recorder.md section 7, steps 1 to 8)."""
    try:
        chain, manifest, sig, problems = read_bundle(source)
    except BundleError as exc:
        report = VerifyReport()
        report.add("fail", "bad_bundle", str(exc))
        return report
    report = verify_chain(chain, pins=pins, anchor_view=anchor_view)
    for problem in problems:
        report.add("fail", "bad_bundle", problem)
    if manifest is None:
        return report
    keys = []
    for line in chain.keys:
        try:
            keys.append(parse_line(line))
        except ValueError:
            break
    path, _ = resolve_key_path(keys, manifest["chain_id"])
    signer = next((k for k in path if k.key_id == manifest["key_id"]), None)
    if signer is None:
        report.add("fail", "untrusted_key", "the manifest key is not on the key path")
    elif not signature_ok(signer.public_raw, BUNDLE_PREFIX + canonical(manifest), sig):
        report.add("fail", "bad_signature", "manifest.sig does not verify")
    return report
