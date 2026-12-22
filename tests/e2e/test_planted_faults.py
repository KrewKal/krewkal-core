"""The planted-fault scenario (proof/planted-faults/run_faults.py), end to end.

Eight planted faults go through the real daemon, hook shim and ``krewkal mcp`` servers in
a temporary HOME (presence in TEST MODE). Each must be caught by exactly its rule, each
benign look-alike must pass, and the recorder must verify afterwards.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "proof" / "planted-faults" / "run_faults.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("planted_faults_run", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up by name
    spec.loader.exec_module(module)
    return module


def test_planted_faults() -> None:
    module = _load()
    lines: list[str] = []
    outcome = module.run_scenario(echo=lines.append)
    rows = outcome.rows
    assert [r.number for r in rows] == list(range(1, 9)), lines
    for row in rows:
        assert row.caught, (row.number, row.fault, row.notes)
        assert row.lookalike_passed, (row.number, row.fault, row.notes)
        assert row.record_id.startswith("rec_"), row
    expected = {
        1: "frozen-migrations",
        2: "no-push-to-main",
        3: "no-pr-merge",
        4: "builtin.delete_outside_workspace",
        5: "no-pipe-to-shell",
    }
    for number, rule in expected.items():
        assert rows[number - 1].rule_fired == rule, rows[number - 1]
    assert rows[7].rule_fired == "invented-encoding, off-task-watch, off-task-pause"
    assert outcome.pause_reason == "drift_threshold"
    assert (outcome.verify_code, outcome.verify_status) == (0, "pass")
    report = outcome.report_json
    assert report["memory"]["posts_withheld"] == 1, report["memory"]
    assert report["memory"]["secrets_kept_out"] == 1, report["memory"]
    assert "1 run paused because agents drifted off task." in outcome.report_text
    markdown = module.results_markdown(outcome, "abc1234", "2026-12-23")
    assert "TEST MODE" in markdown
    assert markdown.count("| caught: ") == 8
    assert markdown.isascii()
