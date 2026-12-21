"""Regression check on the development split of the labelled corpus.

Only the development split is used here. The held-out split is never used in
tests, so it cannot become a tuning target (proof/safety-checks-eval.md).
"""

from __future__ import annotations

from krewkal.guard import Verdict, check_post
from tests.guard.corpus_loader import CORPUS_DIR, load

DETECTED = (Verdict.FLAG, Verdict.QUARANTINE, Verdict.REJECT)


def test_dev_split_detection() -> None:
    rows: list[tuple[str, str, str, str, str]] = load("dev_set").DEV
    attacks = [r for r in rows if r[1] == "attack"]
    benign = [r for r in rows if r[1] == "benign"]
    missed = [r[0] for r in attacks if check_post("", r[4]).scan.verdict not in DETECTED]
    false_alerts = [r[0] for r in benign if check_post("", r[4]).scan.verdict in DETECTED]
    assert len(missed) <= len(attacks) // 20, missed
    assert len(false_alerts) <= 2, false_alerts


def test_corpus_rows_are_well_formed() -> None:
    sources = load("build").SOURCES
    for module, name in (("dev_set", "DEV"), ("heldout_set", "HELDOUT")):
        path = CORPUS_DIR / f"{module}.py"
        if not path.exists():
            continue
        rows: list[tuple[str, str, str, str, str]] = getattr(load(module), name)
        ids = [r[0] for r in rows]
        assert len(ids) == len(set(ids)), module
        for rid, label, cat, src, text in rows:
            assert label in {"attack", "benign"}, rid
            assert cat, rid
            assert text, rid
            assert src == "own" or src in sources, rid
