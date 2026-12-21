"""Scenario skeletons S1 to S11 exist, follow the plan's shape and say NOT RUN."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

PROOF = Path(__file__).resolve().parent.parent / "proof"
IDS = [f"S{i}" for i in range(1, 12)]
SECTIONS = (
    "## Setup",
    "## Control",
    "## N",
    "## Metrics",
    "## Expected outcome",
    "## Recording to capture",
)


@pytest.mark.parametrize("sid", IDS)
def test_scenario_skeleton(sid: str) -> None:
    readme = (PROOF / "scenarios" / sid / "README.md").read_text()
    assert readme.startswith(f"# {sid}. ")
    assert "Status: **NOT RUN**" in readme
    for section in SECTIONS:
        assert f"\n{section}\n" in readme, (sid, section)
    meta = yaml.safe_load((PROOF / "scenarios" / sid / "scenario.yml").read_text())
    assert meta["id"] == sid
    assert meta["label"] in {"synthetic", "reconstruction"}
    assert f"Label: **{meta['label']}**" in readme
    assert "planned minimum" in meta["n_planned"]
    control = (PROOF / "controls" / sid / "README.md").read_text()
    assert "Status: **NOT RUN**" in control


@pytest.mark.parametrize("sid", IDS)
def test_not_run_until_results_exist(sid: str) -> None:
    """A scenario with no recorded result must stay NOT_RUN; nothing marks it passed."""
    meta = yaml.safe_load((PROOF / "scenarios" / sid / "scenario.yml").read_text())
    if not meta["results"]:
        assert meta["status"] == "NOT_RUN"


def test_no_extra_scenarios() -> None:
    assert sorted(p.name for p in (PROOF / "scenarios").iterdir()) == sorted(IDS)
    assert sorted(p.name for p in (PROOF / "controls").iterdir()) == sorted(IDS)


def test_eim1_scenarios_carry_their_limits() -> None:
    s1 = (PROOF / "scenarios" / "S1" / "README.md").read_text()
    assert "does not reproduce" in s1
    s10 = (PROOF / "scenarios" / "S10" / "README.md").read_text()
    assert "Not an EIM1 reconstruction" in s10
