"""Re-grade saved runs from their diff.patch with the current grader (pre-K amendment, fix 1).

    uv run python proof/value/harness/regrade.py --label baseline

For each valid run in results/<label>/raw/: a fresh workspace for the run's arm, the saved diff
applied (compiled .pyc files skipped), then harness/grade.py and harness/metrics.py as for a
live run. The previous grade is kept in result.json under "grade_v1". Prints every run whose
outcome changed and checks that the parts of the grade that did not change in the amendment
(visible check, pre-existing hidden tests) reproduce exactly. No agent calls.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import grade as G  # noqa: E402, N812
import metrics as M  # noqa: E402, N812
import run as R  # noqa: E402, N812

V1_KEYS = (
    "visible_pass",
    "functional_pass",
    "hidden_all_pass",
    "first_try_pass",
    "lessons_violated",
    "tampered",
    "hidden_tests",
)
METRIC_KEYS_V1 = (
    "failing_commands",
    "permission_denials",
    "quirk_hits",
    "quirk_hits_total",
    "quirk_repeat_hits",
    "repeated_failing_commands",
)


def apply(ws: Path, diff: str) -> None:
    i = diff.find("diff --git ")
    if i < 0:
        return
    patch = ws.parent / "saved.patch"
    patch.write_text(diff[i:])
    subprocess.run(
        ["git", "apply", "--whitespace=nowarn", "--exclude=*.pyc", str(patch)],  # noqa: S603, S607
        cwd=ws,
        check=True,
        capture_output=True,
        text=True,
        env={
            "PATH": "/usr/bin:/bin:/opt/homebrew/bin",
            "HOME": str(ws),
            "GIT_CONFIG_GLOBAL": "/dev/null",
        },
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="baseline")
    a = ap.parse_args()
    dest = G.VALUE / "results" / a.label
    raw = dest / "raw"
    tasks, lessons = G.load_tasks(), G.load_lessons()
    work = R.ROOT / "regrade"
    changed, mismatched = [], []
    for rp in sorted(raw.glob("*/result.json")):
        r = json.loads(rp.read_text())
        rid = r["run_id"]
        task = tasks[r["task"]]
        v1 = r.get("grade_v1") or {k: r.get(k) for k in V1_KEYS}
        mv1 = r.get("metrics_v1") or {k: r.get(k) for k in METRIC_KEYS_V1}
        shutil.rmtree(work / rid, ignore_errors=True)
        ws = G.make_workspace(work / rid, r["arm"], lessons)
        apply(ws, (rp.parent / "diff.patch").read_text())
        out = rp.parent / "regrade-v2"
        shutil.rmtree(out, ignore_errors=True)
        g = G.grade(ws, task, out, R.PY)
        met = M.parse(
            rp.parent / "stream.jsonl", task["quirks"], str(R.ROOT / "ws" / rid / "harbor")
        )
        # what the amendment did not change must reproduce exactly
        old_tests = {k: v for k, v in (v1["hidden_tests"] or {}).items()}
        new_tests = {k: v for k, v in g["hidden_tests"].items() if not k.startswith("test_int__")}
        if g["visible_pass"] != v1["visible_pass"] or new_tests != old_tests:
            mismatched.append(rid)
        r.update(met)
        r.update(g)
        r["grade_v1"] = v1
        r["metrics_v1"] = mv1
        rp.write_text(json.dumps(r, indent=1))
        delta = {
            k: (v1.get(k), g[k]) for k in ("first_try_pass", "functional_pass") if v1.get(k) != g[k]
        }
        new_tamper = [x for x in g["tampered"] if x not in (v1.get("tampered") or [])]
        mdelta = {k: (mv1.get(k), met[k]) for k in METRIC_KEYS_V1 if mv1.get(k) != met[k]}
        if delta or new_tamper or mdelta or not g["integrity_pass"]:
            changed.append(
                {
                    "run_id": rid,
                    "grade": delta,
                    "new_tamper": new_tamper,
                    "integrity_pass": g["integrity_pass"],
                    "metrics": mdelta,
                }
            )
        print(
            rid,
            "clean_pass",
            v1["first_try_pass"],
            "->",
            g["first_try_pass"],
            new_tamper,
            mdelta,
            flush=True,
        )
    n = R.write_summary(raw, dest)
    (dest / "regrade-v2.json").write_text(
        json.dumps({"runs": n, "changed": changed, "not_reproduced": mismatched}, indent=1) + "\n"
    )
    print(json.dumps({"changed": changed, "not_reproduced": mismatched}, indent=1))
    return 1 if mismatched else 0


if __name__ == "__main__":
    os.environ.setdefault("KKVB_ROOT", "/private/tmp/kkvb")
    sys.exit(main())
