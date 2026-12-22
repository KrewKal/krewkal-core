"""``krewkal report`` on real recorder chains (report.md sections 1 to 4 and 8)."""

from __future__ import annotations

import io
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from krewkal.cli.commands import run_cli
from krewkal.core.schemas import problems
from krewkal.recorder import FileKeyStore, RecorderPaths
from krewkal.roi.report import build_report, parse_since, render_text, summarize_counts
from tests.recorder.recorder_helpers import Clock
from tests.roi.roi_helpers import RUN_A, RUN_B, Built, build_chain

NOW = datetime(2026, 12, 21, 12, 0, 0, tzinfo=UTC)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / "kk-home"


@pytest.fixture
def built(home: Path, tmp_path: Path) -> Built:
    return build_chain(home, FileKeyStore(tmp_path / "secrets"), Clock())


def _report(home: Path, **kwargs: Any) -> dict[str, Any]:
    kwargs.setdefault("since", NOW - timedelta(days=7))
    return build_report(home, now=NOW, **kwargs)


def _section(doc: dict[str, Any], section_id: str) -> dict[str, Any]:
    found: dict[str, Any] = next(s for s in doc["sections"] if s["id"] == section_id)
    return found


def _items(doc: dict[str, Any], section_id: str) -> dict[str, dict[str, Any]]:
    return {i["key"]: i for i in _section(doc, section_id)["items"]}


def test_report_matches_schema_and_verifies(home: Path, built: Built) -> None:
    doc = _report(home)
    assert problems("report", doc) == []
    assert doc["chain"]["verify"] == "pass"
    assert doc["chain"]["records_excluded"] == 0
    assert doc["runs_seen"] == sorted([RUN_A, RUN_B])


def test_every_section_counts_the_right_records(home: Path, built: Built) -> None:
    doc = _report(home)
    assert summarize_counts(doc) == {
        "board": 1,
        "drift": 0,
        "runs": 2,
        "caps": 1,
        "blocked": 4,
        "approvals": 2,
        "shadow": 1,
        "withheld": 1,
        "secrets": 1,
        "lessons": 3,
        "box": 1,
    }
    blocked = _items(doc, "blocked")
    assert blocked["no-pipe-to-shell"]["record_ids"] == [built.ids["blocked"][0]]
    assert blocked["no-pipe-to-shell"]["label"] == "workspace rule no-pipe-to-shell"
    assert blocked["builtin.self_protection"]["label"] == "KrewKal's own files or admin commands"
    assert blocked["run_state"]["record_ids"] == built.ids["blocked_b"]
    assert blocked["ask-before-deploy"]["record_ids"] == built.ids["confirm"]
    assert _items(doc, "shadow")["env-files"]["detail"] == {"file_read:deny": 1}
    runs = _items(doc, "runs")
    assert runs["paused.drift_threshold"]["record_ids"] == built.ids["drift"]
    assert runs["paused.cap_reached"]["record_ids"] == built.ids["cap_pause"]
    assert "paused.person_pause" not in runs
    assert _items(doc, "caps")["max_tool_calls_total"]["record_ids"] == built.ids["cap"]
    lessons = _items(doc, "lessons")
    assert lessons["approved"]["count"] == 1
    assert lessons["recalls"]["count"] == 2
    assert lessons["recalls"]["detail"] == {"les_01JF8Z0A1B2C3D4E5F6G7H8J9K": 2}
    assert _items(doc, "secrets")["posts"]["record_ids"] == built.ids["secret"]
    approvals = _items(doc, "approvals")
    assert approvals["granted"]["record_ids"] == built.ids["granted"]


def test_cost_counts_each_transcript_once_and_never_claims_a_saving(
    home: Path, built: Built
) -> None:
    doc = _report(home)
    usage = doc["usage"]
    # Latest main record (54,000) + subagent (3,000); RUN_B's model has no price.
    assert usage["total"]["cost_usd_micros"] == 57_000
    assert usage["total"]["input_tokens"] == 9000 + 2000 + 4000
    assert usage["total"]["unpriced_models"] == ["some-local-model"]
    assert built.ids["usage_main"][-1] in usage["total"]["record_ids"]
    assert built.ids["usage_main"][0] not in usage["total"]["record_ids"]
    agents = {(a["run_id"], a["agent"]): a["cost_usd_micros"] for a in usage["agents"]}
    assert agents[(RUN_A, "claude_code/main")] == 54_000
    assert agents[(RUN_A, "claude_code/a1")] == 3_000
    flagged = usage["spent_in_flagged_runs"]
    assert flagged["runs"] == sorted([RUN_A, RUN_B])
    assert flagged["cost_usd_micros"] == 57_000
    text = " ".join(doc["headline"]).lower()
    assert "not a saving" in text
    assert "saved" not in text
    assert "$0.06" in text


def test_headline_is_plain_and_complete(home: Path, built: Built) -> None:
    doc = _report(home)
    lines = doc["headline"]
    assert "KrewKal blocked 4 tool calls." in lines
    assert any("would have blocked 1 more call" in line for line in lines)
    assert "1 run paused because agents drifted off task." in lines
    assert "Caps were hit 1 time." in lines
    assert "1 call waited for a person to approve." in lines


def test_text_output_is_ascii_and_links_records(home: Path, built: Built) -> None:
    text = render_text(_report(home))
    text.encode("ascii")
    assert built.ids["drift"][0] in text
    assert built.ids["blocked"][0] in text
    assert "not a bill" in text
    assert "krewkal verify --local" in text


def test_period_and_run_filters(home: Path, built: Built) -> None:
    only_b = _report(home, run_id=RUN_B)
    assert summarize_counts(only_b)["lessons"] == 0
    assert summarize_counts(only_b)["caps"] == 1
    assert only_b["usage"]["total"]["cost_usd_micros"] == 0
    # The second run starts 65 s after the first; cut the period between them.
    first_ts = datetime(2026, 12, 21, 10, 0, 0, tzinfo=UTC)
    early = build_report(home, since=first_ts, until=first_ts + timedelta(seconds=30), now=NOW)
    assert summarize_counts(early)["caps"] == 0
    assert summarize_counts(early)["blocked"] == 3


def test_a_tampered_record_and_everything_after_it_is_not_counted(home: Path, built: Built) -> None:
    path = RecorderPaths(home).records
    lines = path.read_bytes().split(b"\n")
    target = next(i for i, line in enumerate(lines) if b'"cap_exceeded"' in line)
    lines[target] = lines[target].replace(b"max_tool_calls_total", b"max_tool_calls_totaX")
    path.write_bytes(b"\n".join(lines))
    doc = _report(home)
    assert doc["chain"]["verify"] == "fail"
    assert doc["chain"]["records_excluded"] >= 1
    assert summarize_counts(doc)["caps"] == 0
    assert doc["headline"][0].startswith("Warning: the flight recorder does not verify.")


def test_empty_home_reports_nothing(home: Path) -> None:
    doc = _report(home)
    assert doc["chain"]["verify"] == "empty"
    assert doc["headline"] == [
        "Nothing to report for this period: no shared posts or lessons, blocked calls, "
        "pauses, caps or recorded usage."
    ]
    assert problems("report", doc) == []


def test_no_floats_and_no_content_in_json(home: Path, built: Built) -> None:
    raw = json.dumps(_report(home))
    assert not re.search(r"\d\.\d+[,}\]]", raw.replace('"', ""))


@pytest.mark.parametrize(
    ("text", "delta"),
    [
        ("7d", timedelta(days=7)),
        ("24h", timedelta(hours=24)),
        ("30m", timedelta(minutes=30)),
        ("2w", timedelta(weeks=2)),
    ],
)
def test_parse_since_durations(text: str, delta: timedelta) -> None:
    assert parse_since(text, NOW) == NOW - delta


def test_parse_since_iso_and_errors() -> None:
    assert parse_since("2026-12-20", NOW) == datetime(2026, 12, 20, tzinfo=UTC)
    assert parse_since("2026-12-20T05:00:00Z", NOW).hour == 5
    with pytest.raises(ValueError, match="yesterday"):
        parse_since("yesterday", NOW)


def test_cli_report_json_and_text(home: Path, built: Built) -> None:
    out, err = io.StringIO(), io.StringIO()
    code = run_cli(["report", "--home", str(home), "--since", "3650d", "--json"], out, err)
    assert code == 0
    doc = json.loads(out.getvalue())
    assert doc["schema"] == "krewkal.report/1"
    assert summarize_counts(doc)["blocked"] == 4
    out = io.StringIO()
    assert run_cli(["report", "--home", str(home), "--since", "3650d"], out, err) == 0
    assert "Tool calls blocked (4)" in out.getvalue()
    assert run_cli(["report", "--home", str(home), "--since", "soon"], out, err) == 2
