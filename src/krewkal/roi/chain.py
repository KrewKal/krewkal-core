"""Read the signed flight recorder for reports: verify first, then hand out the records.

Reports count only records the verifier trusts. When verify fails at a sequence number,
records from that number on are left out and the report says how many. Records after the
last signed checkpoint are counted and reported as unsigned, because verify treats them
as a gap, not a failure (recorder.md section 7, step 5).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from krewkal.recorder.files import RecorderPaths, parse_line
from krewkal.recorder.ids import parse_ts
from krewkal.recorder.verify import local_chain_data, verify_chain


@dataclass
class ChainView:
    """Trusted records plus what verify said about the chain."""

    chain_id: str | None
    status: str
    findings: list[dict[str, Any]]
    records: list[dict[str, Any]] = field(default_factory=list)
    excluded: int = 0
    unsigned: int = 0
    last_checkpoint_seq: int | None = None

    def summary(self) -> dict[str, Any]:
        """The ``chain`` object of a ``krewkal.report/1`` document."""
        return {
            "chain_id": self.chain_id,
            "verify": self.status,
            "finding_codes": sorted({str(f["code"]) for f in self.findings}),
            "records_read": len(self.records),
            "records_excluded": self.excluded,
            "records_unsigned": self.unsigned,
            "last_checkpoint_seq": self.last_checkpoint_seq,
        }


def record_time(record: dict[str, Any]) -> datetime:
    """The record's ``ts`` as an aware datetime."""
    return parse_ts(str(record["ts"]))


def load_chain(home: Path, *, now: datetime | None = None) -> ChainView:
    """Verify the chain under ``home`` and return the records it trusts."""
    directory = RecorderPaths(home).directory
    if not (directory / "records.jsonl").exists():
        return ChainView(chain_id=None, status="empty", findings=[])
    data = local_chain_data(directory)
    report = verify_chain(data, now=now)
    findings = [f.to_json() for f in report.findings if f.severity != "info"]
    fail_seqs = [f.seq for f in report.findings if f.severity == "fail" and f.seq is not None]
    stop = min(fail_seqs) if fail_seqs else None
    view = ChainView(
        chain_id=report.chain_id,
        status=report.status,
        findings=findings,
        last_checkpoint_seq=report.last_checkpoint_seq,
    )
    for line in data.records:
        try:
            record = parse_line(line)
        except ValueError:
            view.excluded += 1
            continue
        if not isinstance(record, dict) or not isinstance(record.get("seq"), int):
            view.excluded += 1
            continue
        if stop is not None and record["seq"] >= stop:
            view.excluded += 1
            continue
        view.records.append(record)
    cp = report.last_checkpoint_seq
    view.unsigned = sum(
        1 for r in view.records if (cp is None or r["seq"] > cp) and r.get("type") != "checkpoint"
    )
    return view
