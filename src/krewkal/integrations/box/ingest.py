"""Turn Box deny decisions into signed KrewKal records (docs/contracts/box.md section 4).

For each new deny: a ``box.denied`` record (actor ``box``), an ``incident`` record (the
recorder sink signs the chain head after every incident) and an ``alert`` (severity
``high`` when enforced, ``medium`` when Box only logged it). Permits are counted per
action and not recorded one by one. Malformed lines are counted and reported once per
ingest call as one alert; they never stop ingest.

Records carry no free text from the agent. The rule's ``description`` is the profile's own
text (KrewKal wrote most of them), cut to printable ASCII. A path inside the workspace is
stored workspace-relative as ``file.path``; any other path is hashed into
``krewkal.path_sha256``. Box's ``reason`` text, which the agent saw, is not stored.

Each decision is keyed on the Box run id and the record's span id, and the keys already
ingested are kept in a state file, so tailing and a later ``box ingest`` of the same file
never write a record twice.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from krewkal.core.paths import atomic_write, ensure_private_dir
from krewkal.core.seams import Actor, RecordSink
from krewkal.integrations.box.otlp import BoxDecision, RecordsTail, parse_line

BOX = Actor(kind="box")
DAEMON = Actor(kind="daemon")
MAX_SEEN = 100_000
MAX_ATTR = 256


@dataclass
class IngestResult:
    """What one ingest call did."""

    denies: int = 0
    duplicates: int = 0
    permits: Counter[str] = field(default_factory=Counter)
    malformed: int = 0
    lines: int = 0

    def to_json(self) -> dict[str, Any]:
        """Local API form (``box.ingest`` result)."""
        return {
            "ingested": self.lines,
            "denies": self.denies,
            "duplicates": self.duplicates,
            "permits": dict(sorted(self.permits.items())),
            "malformed": self.malformed,
        }


def _ascii(text: str, limit: int = MAX_ATTR) -> str:
    cleaned = "".join(c if 0x20 <= ord(c) < 0x7F else " " for c in text)
    return " ".join(cleaned.split())[:limit]


def _sha256(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()


def _expand(path: str, user_home: str) -> str:
    """Box writes paths under the operator's home as ``~/...``."""
    if path.startswith("~/"):
        return os.path.join(user_home, path[2:])
    return path


class IngestState:
    """Byte offsets per records file and the decision keys already written. File-backed."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.offsets: dict[str, int] = {}
        self.seen: set[str] = set()
        self._lock = threading.Lock()
        if path is not None and path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                self.offsets = {str(k): int(v) for k, v in data.get("offsets", {}).items()}
                self.seen = {str(k) for k in data.get("seen", [])}
            except (ValueError, TypeError, AttributeError, OSError):
                self.offsets, self.seen = {}, set()

    def save(self) -> None:
        """Write the state file (0600)."""
        if self.path is None:
            return
        with self._lock:
            seen = sorted(self.seen)[-MAX_SEEN:]
            body = json.dumps({"offsets": self.offsets, "seen": seen}, sort_keys=True)
            ensure_private_dir(self.path.parent)
            atomic_write(self.path, body + "\n", mode=0o600)


class BoxIngestor:
    """Writes records for one KrewKal run's Box decisions."""

    def __init__(  # noqa: PLR0913 - one ingestor per run, wired once
        self,
        records: RecordSink,
        *,
        run_id: str | None,
        workspace_root: str,
        user_home: str,
        tool: str | None = None,
        state: IngestState | None = None,
    ) -> None:
        self.records = records
        self.run_id = run_id
        self.workspace_root = os.path.normpath(workspace_root)
        self.user_home = os.path.normpath(user_home)
        self.tool = tool
        self.state = state or IngestState(None)
        self._lock = threading.Lock()

    def _path_attrs(self, decision: BoxDecision) -> dict[str, Any]:
        raw = decision.file_path or (decision.resource if decision.action.startswith("fs:") else "")
        if not raw:
            return {}
        path = os.path.normpath(_expand(raw, self.user_home))
        root = self.workspace_root
        if path.startswith(root + os.sep):
            rel = path[len(root) + 1 :]
            if rel.isascii() and len(rel) <= MAX_ATTR and rel.isprintable():
                return {"file.path": rel}
        return {"krewkal.path_sha256": _sha256(path)}

    def deny_attrs(self, decision: BoxDecision) -> dict[str, Any]:
        """``box.denied`` attributes (record.schema.json: no free text from agents)."""
        attrs: dict[str, Any] = {
            "krewkal.box.action": _ascii(decision.action, 64),
            "krewkal.box.rule": _ascii(decision.rule, 128),
            "krewkal.box.run_id": _ascii(decision.box_run_id, 128),
            "krewkal.box.cause": _ascii(decision.cause, 64),
            "krewkal.box.enforced": decision.enforced,
            "krewkal.severity": "high" if decision.enforced else "medium",
        }
        if decision.description:
            attrs["krewkal.box.description"] = _ascii(decision.description)
        attrs.update(self._path_attrs(decision))
        if decision.server_address:
            attrs["server.address"] = _ascii(decision.server_address, 253)
        if decision.server_port is not None:
            attrs["server.port"] = decision.server_port
        return attrs

    def _write_deny(self, decision: BoxDecision) -> None:
        attrs = self.deny_attrs(decision)
        severity = attrs["krewkal.severity"]
        actor = Actor(kind="box", tool=self.tool) if self.tool else BOX
        self.records.append("box.denied", actor=actor.to_dict(), attrs=attrs, run_id=self.run_id)
        incident = {
            "krewkal.severity": severity,
            "krewkal.box.rule": attrs["krewkal.box.rule"],
            "krewkal.box.action": attrs["krewkal.box.action"],
            "krewkal.box.run_id": attrs["krewkal.box.run_id"],
            "error.type": "box_denied",
        }
        self.records.append("incident", actor=DAEMON.to_dict(), attrs=incident, run_id=self.run_id)
        self.records.append(
            "alert", actor=DAEMON.to_dict(), attrs=dict(incident), run_id=self.run_id
        )

    def ingest(self, decisions: Iterable[BoxDecision], result: IngestResult) -> None:
        """Write records for new denies and count permits."""
        with self._lock:
            for decision in decisions:
                if decision.verdict == "permit":
                    result.permits[decision.action] += 1
                    continue
                if decision.key in self.state.seen:
                    result.duplicates += 1
                    continue
                self._write_deny(decision)
                self.state.seen.add(decision.key)
                result.denies += 1

    def ingest_lines(self, lines: Iterable[bytes | str]) -> IngestResult:
        """Parse and ingest lines; report malformed ones once."""
        result = IngestResult()
        for line in lines:
            result.lines += 1
            parsed = parse_line(line)
            result.malformed += parsed.malformed
            self.ingest(parsed.decisions, result)
        self._report_malformed(result)
        return result

    def ingest_file(self, path: Path, *, from_start: bool = False) -> IngestResult:
        """Ingest the lines of ``path`` not read before (all of them with ``from_start``)."""
        key = str(path)
        tail = RecordsTail(path, 0 if from_start else self.state.offsets.get(key, 0))
        result = self.ingest_lines(tail.read())
        self.state.offsets[key] = max(tail.offset, self.state.offsets.get(key, 0))
        self.state.save()
        return result

    def _report_malformed(self, result: IngestResult) -> None:
        if result.malformed:
            self.records.append(
                "alert",
                actor=DAEMON.to_dict(),
                attrs={
                    "error.type": "box_record_malformed",
                    "krewkal.box.malformed": result.malformed,
                },
                run_id=self.run_id,
            )


def summary(results: Iterable[IngestResult]) -> Mapping[str, Any]:
    """Combine results for a run summary."""
    total = IngestResult()
    for r in results:
        total.denies += r.denies
        total.duplicates += r.duplicates
        total.permits.update(r.permits)
        total.malformed += r.malformed
        total.lines += r.lines
    return total.to_json()
