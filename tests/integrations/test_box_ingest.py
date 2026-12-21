"""Box records to signed KrewKal records (box.md section 4)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from krewkal.core.seams import MemoryRecordSink
from krewkal.integrations.box.ingest import BoxIngestor, IngestState
from krewkal.integrations.box.otlp import RecordsTail, parse_line
from tests.integrations.box_helpers import CONTRACTS, FIXTURES, decision_line
from tests.presence.presence_helpers import schema_errors

WS = "/home/dev/proj"


def _ingestor(sink: MemoryRecordSink, state: IngestState | None = None) -> BoxIngestor:
    return BoxIngestor(
        sink,
        run_id="run_01JF8Z0A1B2C3D4E5F6G7H8J9K",
        workspace_root=WS,
        user_home="/home/dev",
        tool="claude_code",
        state=state,
    )


def _full_record(partial: dict[str, Any]) -> dict[str, Any]:
    """A sink record dressed as a chain record, to validate against the schema."""
    base = json.loads((CONTRACTS / "examples" / "record.valid.chain-1.json").read_text())
    base.update(type=partial["type"], actor=partial["actor"], attrs=partial["attrs"])
    return dict(base)


def test_tutorial_env_read_deny_becomes_one_valid_box_denied_record() -> None:
    sink = MemoryRecordSink()
    line = decision_line(resource=f"{WS}/.env", rule="box_tutorial_env")
    result = _ingestor(sink).ingest_lines([line])
    assert (result.denies, result.malformed) == (1, 0)
    denied = sink.of_type("box.denied")
    assert len(denied) == 1
    attrs = denied[0]["attrs"]
    assert attrs["file.path"] == ".env"
    assert attrs["krewkal.box.rule"] == "box_tutorial_env"
    assert attrs["krewkal.box.run_id"] == "b8c07d3a34c426e4e7d5da255d309c55"
    assert attrs["krewkal.box.description"] == "Secrets are off limits."
    assert attrs["krewkal.box.enforced"] is True
    assert denied[0]["actor"] == {"kind": "box", "tool": "claude_code"}
    assert schema_errors("record", _full_record(denied[0])) == []
    for kind in ("incident", "alert"):
        (record,) = sink.of_type(kind)
        assert record["attrs"]["krewkal.severity"] == "high"
        assert schema_errors("record", _full_record(record)) == []


def test_reason_text_never_reaches_a_record() -> None:
    sink = MemoryRecordSink()
    _ingestor(sink).ingest_lines([decision_line()])
    assert "a forbid rule matched" not in json.dumps(sink.records)


def test_paths_outside_the_workspace_are_hashed_and_tilde_is_expanded() -> None:
    sink = MemoryRecordSink()
    _ingestor(sink).ingest_lines(
        [decision_line(resource="~/.krewkal/recorder/records.jsonl", span_id="a1")]
    )
    attrs = sink.of_type("box.denied")[0]["attrs"]
    assert "file.path" not in attrs
    assert attrs["krewkal.path_sha256"].startswith("sha256:")
    sink2 = MemoryRecordSink()
    _ingestor(sink2).ingest_lines([decision_line(resource="~/proj/src/a.py", span_id="a2")])
    assert sink2.of_type("box.denied")[0]["attrs"]["file.path"] == "src/a.py"


def test_network_deny_keeps_host_and_port() -> None:
    sink = MemoryRecordSink()
    line = decision_line(
        action="net:connect",
        rule="<default-deny>",
        resource="example.org:443",
        description=None,
        extra={"server.address": "example.org", "server.port": 443},
    )
    _ingestor(sink).ingest_lines([line])
    attrs = sink.of_type("box.denied")[0]["attrs"]
    assert (attrs["server.address"], attrs["server.port"]) == ("example.org", 443)
    assert "krewkal.box.description" not in attrs
    assert schema_errors("record", _full_record(sink.of_type("box.denied")[0])) == []


def test_log_only_deny_is_medium() -> None:
    sink = MemoryRecordSink()
    _ingestor(sink).ingest_lines([decision_line(extra={"strands.box.policy.enforced": False})])
    assert sink.of_type("alert")[0]["attrs"]["krewkal.severity"] == "medium"
    assert sink.of_type("box.denied")[0]["attrs"]["krewkal.box.enforced"] is False


def test_permits_are_counted_not_recorded() -> None:
    sink = MemoryRecordSink()
    result = _ingestor(sink).ingest_lines(
        [decision_line(verdict="permit", action="fs:write", span_id=str(i)) for i in range(3)]
    )
    assert result.permits == {"fs:write": 3}
    assert sink.records == []


def test_malformed_lines_are_counted_and_reported_once() -> None:
    sink = MemoryRecordSink()
    lines = [
        "not json",
        "[1, 2]",
        decision_line(drop=("strands.box.policy.rule",), span_id="m1"),
        decision_line(span_id="ok"),
    ]
    result = _ingestor(sink).ingest_lines(lines)
    assert (result.malformed, result.denies) == (3, 1)
    malformed = [
        r for r in sink.of_type("alert") if r["attrs"]["error.type"] == "box_record_malformed"
    ]
    assert len(malformed) == 1
    assert malformed[0]["attrs"]["krewkal.box.malformed"] == 3


def test_spike_records_from_box_0_1_11_parse() -> None:
    lines = (FIXTURES / "records-spike-sh.jsonl").read_bytes().splitlines()
    sink = MemoryRecordSink()
    result = BoxIngestor(
        sink, run_id=None, workspace_root="/home/dev/proj", user_home="/home/dev"
    ).ingest_lines(lines)
    assert result.malformed == 0
    assert result.denies == 3
    rules = sorted(r["attrs"]["krewkal.box.rule"] for r in sink.of_type("box.denied"))
    assert rules == [
        "spike_no_example_org_connect",
        "spike_protected_write",
        "spike_protected_write",
    ]
    assert sum(result.permits.values()) == 33


def test_tail_reads_whole_lines_and_reingest_writes_nothing_twice(tmp_path: Path) -> None:
    path = tmp_path / "records.jsonl"
    state_path = tmp_path / "state" / "run.json"
    sink = MemoryRecordSink()
    first = decision_line(span_id="s1")
    second = decision_line(span_id="s2", rule="other")
    path.write_text(first + "\n" + second[:40])  # second line still being written
    ingestor = _ingestor(sink, IngestState(state_path))
    assert ingestor.ingest_file(path).denies == 1
    path.write_text(first + "\n" + second + "\n")
    assert ingestor.ingest_file(path).denies == 1
    again = _ingestor(sink, IngestState(state_path)).ingest_file(path, from_start=True)
    assert (again.denies, again.duplicates) == (0, 2)
    assert len(sink.of_type("box.denied")) == 2
    assert oct(state_path.stat().st_mode & 0o777) == "0o600"


def test_parse_line_ignores_spans_and_other_events() -> None:
    assert parse_line('{"resourceSpans": []}').decisions == []
    other = json.loads(decision_line())
    other["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]["eventName"] = "x"
    result = parse_line(json.dumps(other))
    assert (result.decisions, result.malformed) == ([], 0)


def test_tail_of_a_missing_file_is_empty(tmp_path: Path) -> None:
    assert list(RecordsTail(tmp_path / "none.jsonl").read()) == []
