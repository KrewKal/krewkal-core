"""Read Box policy decisions from a run's ``records.jsonl`` (docs/contracts/box.md section 4).

Box 0.1.11 writes OTLP/JSON export batches, one per line, live during the run. Policy
decisions are log records in scope ``strands-box.policy`` with ``eventName``
``strands.box.policy.decision`` and ``severityText`` ``permit`` or ``deny``. The Box run id
sits in the resource attributes (``strands.box.run.id``), the rest in the log record's.

Only the standard library is used. Parsing never raises on bad input: a line that is not
JSON, or a decision without its required attributes, is counted as malformed.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DECISION_EVENT = "strands.box.policy.decision"
POLICY_SCOPE = "strands-box.policy"
REQUIRED = ("strands.box.policy.action", "strands.box.policy.rule", "strands.box.policy.verdict")
MAX_LINE = 4 << 20


@dataclass(frozen=True)
class BoxDecision:
    """One policy decision Box recorded."""

    box_run_id: str
    span_id: str
    verdict: str
    action: str
    rule: str
    resource: str = ""
    cause: str = ""
    description: str = ""
    reason: str = ""
    enforced: bool = True
    file_path: str | None = None
    server_address: str | None = None
    server_port: int | None = None
    process_command: str | None = None
    time_unix_nano: int = 0

    @property
    def key(self) -> str:
        """Unique per decision: Box run id and the record's span id."""
        return f"{self.box_run_id}/{self.span_id}"


@dataclass
class ParseResult:
    """Decisions found in some lines, and how many lines or records were malformed."""

    decisions: list[BoxDecision] = field(default_factory=list)
    malformed: int = 0


def _value(raw: Any) -> Any:
    """An OTLP ``AnyValue`` as a plain Python value."""
    if not isinstance(raw, Mapping):
        return None
    for key in ("stringValue", "boolValue", "doubleValue"):
        if key in raw:
            return raw[key]
    if "intValue" in raw:
        try:
            return int(raw["intValue"])
        except (TypeError, ValueError):
            return None
    if "arrayValue" in raw and isinstance(raw["arrayValue"], Mapping):
        values = raw["arrayValue"].get("values")
        return [_value(v) for v in values] if isinstance(values, list) else []
    return None


def attributes(items: Any) -> dict[str, Any]:
    """OTLP attribute list as a dict; entries that are not ``{key, value}`` are skipped."""
    out: dict[str, Any] = {}
    if isinstance(items, list):
        for item in items:
            if isinstance(item, Mapping) and isinstance(item.get("key"), str):
                out[item["key"]] = _value(item.get("value"))
    return out


def _str(attrs: Mapping[str, Any], key: str) -> str:
    value = attrs.get(key)
    return value if isinstance(value, str) else ""


def _decision(run_id: str, record: Mapping[str, Any]) -> BoxDecision | None:
    attrs = attributes(record.get("attributes"))
    if not run_id or any(not _str(attrs, k) for k in REQUIRED):
        return None
    verdict = _str(attrs, "strands.box.policy.verdict")
    severity = record.get("severityText")
    if verdict not in ("permit", "deny") or (isinstance(severity, str) and severity != verdict):
        return None
    enforced = attrs.get("strands.box.policy.enforced")
    port = attrs.get("server.port")
    try:
        nanos = int(record.get("timeUnixNano") or 0)
    except (TypeError, ValueError):
        nanos = 0
    return BoxDecision(
        box_run_id=run_id,
        span_id=str(record.get("spanId") or f"t{nanos}"),
        verdict=verdict,
        action=_str(attrs, "strands.box.policy.action"),
        rule=_str(attrs, "strands.box.policy.rule"),
        resource=_str(attrs, "strands.box.policy.resource"),
        cause=_str(attrs, "strands.box.policy.cause"),
        description=_str(attrs, "strands.box.policy.description"),
        reason=_str(attrs, "strands.box.policy.reason"),
        enforced=enforced if isinstance(enforced, bool) else True,
        file_path=_str(attrs, "file.path") or None,
        server_address=_str(attrs, "server.address") or None,
        server_port=port if isinstance(port, int) and not isinstance(port, bool) else None,
        process_command=_str(attrs, "process.command") or None,
        time_unix_nano=nanos,
    )


def parse_line(line: bytes | str) -> ParseResult:  # noqa: PLR0911, PLR0912 - flat checks
    """Policy decisions in one ``records.jsonl`` line."""
    result = ParseResult()
    if isinstance(line, bytes):
        if len(line) > MAX_LINE:
            result.malformed += 1
            return result
        try:
            line = line.decode("utf-8")
        except UnicodeDecodeError:
            result.malformed += 1
            return result
    if not line.strip():
        return result
    try:
        batch = json.loads(line)
    except ValueError:
        result.malformed += 1
        return result
    if not isinstance(batch, Mapping):
        result.malformed += 1
        return result
    resource_logs = batch.get("resourceLogs")
    if not isinstance(resource_logs, list):
        return result  # spans and metrics carry no decisions
    for resource_log in resource_logs:
        if not isinstance(resource_log, Mapping):
            result.malformed += 1
            continue
        resource = resource_log.get("resource")
        run_id = _str(
            attributes(resource.get("attributes") if isinstance(resource, Mapping) else None),
            "strands.box.run.id",
        )
        for scope_log in resource_log.get("scopeLogs") or []:
            if not isinstance(scope_log, Mapping):
                result.malformed += 1
                continue
            for record in scope_log.get("logRecords") or []:
                if not isinstance(record, Mapping) or record.get("eventName") != DECISION_EVENT:
                    continue
                decision = _decision(run_id, record)
                if decision is None:
                    result.malformed += 1
                else:
                    result.decisions.append(decision)
    return result


class RecordsTail:
    """Reads a growing ``records.jsonl`` from a saved byte offset, whole lines only."""

    def __init__(self, path: Path, offset: int = 0) -> None:
        self.path = path
        self.offset = offset

    def read(self) -> Iterator[bytes]:
        """Yield the complete lines written since the last call."""
        try:
            with self.path.open("rb") as fh:
                fh.seek(self.offset)
                data = fh.read()
        except FileNotFoundError:
            return
        end = data.rfind(b"\n")
        if end < 0:
            return
        chunk = data[: end + 1]
        self.offset += len(chunk)
        yield from chunk.splitlines()
