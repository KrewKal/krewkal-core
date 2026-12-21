"""Flight recorder: hash-chained, content-free audit records, Ed25519-signed checkpoints,
key rotation, anchoring to a protected git remote, offline verify and signed incident
bundles. Contract: docs/contracts/recorder.md.

The daemon uses :class:`Recorder`::

    rec = Recorder.create(home)            # once, at init (presence checked by the caller)
    rec = Recorder.open(home, pid=pid)     # on every daemon start
    rec.append("decision", actor={...}, attrs={...}, run_id=run_id)
    rec.checkpoint("state_change")
    rec.tick(run_active=True)              # every few seconds
    rec.push_anchors()                     # from a worker thread
    rec.export(run_id, out_path, ExportInputs(run=run_obj), scrub="standard")
    rec.close()

Verifiers use :func:`verify_local` and :func:`verify_bundle`, which read files only.
Any append failure raises :class:`RecorderUnavailableError` (local API error 1019).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from krewkal.recorder.anchor import AnchorConfig, AnchorError, AnchorView, GitAnchor
from krewkal.recorder.bundle import BundleError, ContentItem, ExportInputs, verify_bundle
from krewkal.recorder.files import RecorderPaths
from krewkal.recorder.hashing import content_hash, record_hash
from krewkal.recorder.keys import FileKeyStore, KeyStore, MacKeychainStore, default_keystore
from krewkal.recorder.recorder import AnchorPushResult, ExportResult, Recorder
from krewkal.recorder.scrub import ScrubPreset
from krewkal.recorder.validate import RecorderUnavailableError, RecordRejectedError
from krewkal.recorder.verify import Finding, VerifyReport, local_chain_data, verify_chain

__all__ = [
    "AnchorConfig",
    "AnchorError",
    "AnchorPushResult",
    "AnchorView",
    "BundleError",
    "ContentItem",
    "ExportInputs",
    "ExportResult",
    "FileKeyStore",
    "Finding",
    "GitAnchor",
    "KeyStore",
    "MacKeychainStore",
    "RecordRejectedError",
    "Recorder",
    "RecorderPaths",
    "RecorderUnavailableError",
    "ScrubPreset",
    "VerifyReport",
    "content_hash",
    "default_keystore",
    "record_hash",
    "verify_bundle",
    "verify_local",
]


def verify_local(
    home: Path,
    *,
    pins: Sequence[str] = (),
    anchor: GitAnchor | None = None,
    now: datetime | None = None,
    daemon_running: bool = False,
) -> VerifyReport:
    """Verify the chain under ``$KREWKAL_HOME/recorder`` (``krewkal verify --local``).

    With ``anchor``, the anchor branch is fetched read-only and compared (step 8); a
    failure to read it is reported as a failure, not skipped.
    """
    data = local_chain_data(RecorderPaths(home).directory)
    view: AnchorView | None = None
    anchor_problem: str | None = None
    if anchor is not None:
        try:
            view = anchor.read(data.chain_id or "")
        except AnchorError as exc:
            anchor_problem = str(exc)
    report = verify_chain(data, pins=pins, anchor_view=view, now=now, daemon_running=daemon_running)
    if anchor_problem is not None:
        report.add("fail", "anchor_unreachable", anchor_problem)
    return report
