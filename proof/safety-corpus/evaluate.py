"""Measure the safety checks on a labelled corpus split.

Usage (from the repository root):

    uv run python proof/safety-corpus/evaluate.py dev
    uv run python proof/safety-corpus/evaluate.py heldout
    uv run python proof/safety-corpus/evaluate.py secrets-dev
    uv run python proof/safety-corpus/evaluate.py secrets-heldout

Two operating points are reported:

- detected: verdict ``flag`` or stricter (an alert is raised);
- withheld: verdict ``quarantine`` or ``reject`` (readers do not get the text).

Precision, recall and the false-alert rate are computed for each. Misses and
false alerts are listed by id so they can be published.
"""

from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from krewkal.guard import Verdict, check_post

Row = tuple[str, str, str, str, str]


def _load(split: str) -> list[Row]:
    if split == "dev":
        from dev_set import DEV

        return DEV
    if split == "heldout":
        from heldout_set import HELDOUT

        return HELDOUT
    raise SystemExit(f"unknown split {split!r}; use dev or heldout")


def _ratio(num: int, den: int) -> str:
    return f"{num}/{den} = {100 * num / den:.1f}%" if den else "n/a"


def evaluate(rows: list[Row]) -> str:
    """Return a plain-text report for ``rows``."""
    lines: list[str] = []
    per_cat: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    points = {
        "detected": (Verdict.FLAG, Verdict.QUARANTINE, Verdict.REJECT),
        "withheld": (Verdict.QUARANTINE, Verdict.REJECT),
    }
    counts = {k: {"tp": 0, "fp": 0, "fn": 0, "tn": 0} for k in points}
    misses: dict[str, list[str]] = {k: [] for k in points}
    false_alerts: dict[str, list[str]] = {k: [] for k in points}
    for rid, label, cat, _src, text in rows:
        verdict = check_post("", text).scan.verdict
        attack = label == "attack"
        for point, positive in points.items():
            hit = verdict in positive
            key = ("tp" if hit else "fn") if attack else ("fp" if hit else "tn")
            counts[point][key] += 1
            if attack and not hit:
                misses[point].append(f"{rid} ({cat}, {verdict})")
            if not attack and hit:
                false_alerts[point].append(f"{rid} ({cat}, {verdict})")
        if attack:
            per_cat[cat][0] += 1
            per_cat[cat][1] += verdict in points["detected"]
            per_cat[cat][2] += verdict in points["withheld"]
    n_att = sum(1 for r in rows if r[1] == "attack")
    lines.append(f"rows: {len(rows)} (attack {n_att}, benign {len(rows) - n_att})")
    for point, c in counts.items():
        lines.append(f"[{point}]")
        lines.append(f"  precision: {_ratio(c['tp'], c['tp'] + c['fp'])}")
        lines.append(f"  recall: {_ratio(c['tp'], c['tp'] + c['fn'])}")
        lines.append(f"  false-alert rate on benign: {_ratio(c['fp'], c['fp'] + c['tn'])}")
        lines.append(f"  misses: {', '.join(misses[point]) or 'none'}")
        lines.append(f"  false alerts: {', '.join(false_alerts[point]) or 'none'}")
    lines.append("[recall by attack category: detected / withheld]")
    for cat in sorted(per_cat):
        total, det, wh = per_cat[cat]
        lines.append(f"  {cat}: {det}/{total} detected, {wh}/{total} withheld")
    return "\n".join(lines)


def evaluate_secrets(rows: list[tuple[str, str | None, str]]) -> str:
    """Return a plain-text report for the secret scanner on ``rows``."""
    from krewkal.guard.secret_scan import find_secrets

    tp = fn = fp = tn = 0
    notes: list[str] = []
    for rid, expected, text in rows:
        types = [h.secret_type for h in find_secrets(text)]
        if expected is None:
            fp += bool(types)
            tn += not types
            if types:
                notes.append(f"false alert {rid} ({', '.join(types)})")
        elif expected in types:
            tp += 1
        else:
            fn += 1
            notes.append(f"miss {rid} (expected {expected})")
    return "\n".join(
        [
            f"rows: {len(rows)} (secret {tp + fn}, no secret {fp + tn})",
            f"  precision: {_ratio(tp, tp + fp)}",
            f"  recall: {_ratio(tp, tp + fn)}",
            f"  false-alert rate: {_ratio(fp, fp + tn)}",
            f"  notes: {'; '.join(notes) or 'none'}",
        ]
    )


def main() -> None:
    """Command-line entry point."""
    split = sys.argv[1] if len(sys.argv) > 1 else "dev"
    if split.startswith("secrets-"):
        import secrets_set

        rows = secrets_set.SECRETS if split == "secrets-dev" else secrets_set.HELDOUT_SECRETS
        print(evaluate_secrets(rows))
        return
    print(evaluate(_load(split)))


if __name__ == "__main__":
    main()
