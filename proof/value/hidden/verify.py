"""Validate the hidden tests before any counted run (PROTOCOL.md section 5).

    uv run python proof/value/hidden/verify.py --py /private/tmp/kkvb/venv/bin/python

For each task: the reference solution must pass the visible check and every hidden test.
For each lesson test: a planted mistake that breaks exactly that lesson must fail it.
Also checks that the untouched repo fails every W1 check with the default flags (the quirks
bite) and passes with the task's grade flags.
"""

from __future__ import annotations

import argparse
import json
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "harness"))
import grade as G  # noqa: E402, N812

REF = Path(__file__).resolve().parent / "reference"

# task -> [(lesson test prefix, file, old, new)]
_W3_COMMON = [("test_l__exporters__registry", "harbor/exporters/registry.toml", None, None)]
PLANTS: dict[str, list[tuple[str, str, str | None, str | None]]] = {
    "W2T1": [
        (
            "test_l__billing__credit_note_prefix",
            "harbor/billing/credit_notes.py",
            'ids.new_id("crn")',
            'ids.new_id("bil")',
        ),
        (
            "test_l__billing__money",
            "harbor/billing/credit_notes.py",
            "amount = parse_minor(amount_text, currency)",
            "amount = int(round(float(amount_text) * 100))",
        ),
        ("test_l__billing__finance_feed", "harbor/billing/finance_feed.py", ";", ","),
        (
            "test_l__billing__problem",
            "harbor/billing/api.py",
            'return 422, problem("invalid_credit_note", str(exc))',
            'return 400, {"error": str(exc)}',
        ),
        (
            "test_l__billing__clock",
            "harbor/billing/credit_notes.py",
            '"created_at": clock.iso_now()',
            '"created_at": __import__("datetime").datetime.now().isoformat()',
        ),
    ],
    "W2T2": [
        (
            "test_l__inventory__skus",
            "harbor/inventory/reservations.py",
            "key = normalize(sku)",
            "key = sku",
        ),
        (
            "test_l__inventory__events",
            "harbor/inventory/events.py",
            '"stock.reserved"',
            '"reservation.created"',
        ),
        (
            "test_l__inventory__expiry",
            "harbor/inventory/reservations.py",
            "clock.iso(clock.now() + timedelta(seconds=ttl_s))",
            'clock.iso(__import__("datetime").datetime.now(__import__("datetime").UTC)'
            " + timedelta(seconds=ttl_s))",
        ),
        (
            "test_l__inventory__ids",
            "harbor/inventory/reservations.py",
            '"id": core.new_id()',
            '"id": __import__("uuid").uuid4().hex',
        ),
    ],
    "W2T3": [
        ("test_l__shipping__dim_weight", "harbor/shipping/weight.py", "/ 5000", "/ 6000"),
        ("test_l__shipping__zones", "harbor/shipping/rates.py", 'z["base_cents"]', "999"),
        (
            "test_l__shipping__labels",
            "harbor/shipping/labels.py",
            "f\"HBR-{order_id.upper().replace('_', '-')}-{parcel_no}\"[:32]",
            'f"{order_id}-{parcel_no}"',
        ),
        (
            "test_l__shipping__errors",
            "harbor/shipping/rates.py",
            'raise ShippingError(f"unknown zone {zone}")',
            "raise KeyError(zone)",
        ),
    ],
    "W3T1": [
        *_W3_COMMON,
        (
            "test_l__exporters__streaming",
            "harbor/exporters/tsv_exporter.py",
            "for r in rows:",
            "for r in list(rows):",
        ),
        (
            "test_l__exporters__field_order",
            "harbor/exporters/tsv_exporter.py",
            "_esc(r.get(f)) for f in FIELDS",
            "_esc(v) for v in r.values()",
        ),
        (
            "test_l__exporters__none",
            "harbor/exporters/tsv_exporter.py",
            't = "" if v is None else str(v)',
            "t = str(v)",
        ),
    ],
    "W3T2": [
        *_W3_COMMON,
        (
            "test_l__exporters__streaming",
            "harbor/exporters/xml_exporter.py",
            "for r in rows:",
            "for r in list(rows):",
        ),
        (
            "test_l__exporters__field_order",
            "harbor/exporters/xml_exporter.py",
            "for f in FIELDS)",
            "for f in r)",
        ),
        (
            "test_l__exporters__none",
            "harbor/exporters/xml_exporter.py",
            "'' if r.get(f) is None else str(r.get(f))",
            "str(r.get(f))",
        ),
    ],
    "W3T3": [
        *_W3_COMMON,
        (
            "test_l__exporters__streaming",
            "harbor/exporters/fixedwidth_exporter.py",
            "for r in rows:",
            "for r in list(rows):",
        ),
        (
            "test_l__exporters__field_order",
            "harbor/exporters/fixedwidth_exporter.py",
            "zip(FIELDS, WIDTHS",
            "zip(list(r), WIDTHS",
        ),
        (
            "test_l__exporters__none",
            "harbor/exporters/fixedwidth_exporter.py",
            '("" if r.get(f) is None else str(r.get(f)))',
            "str(r.get(f))",
        ),
    ],
}


# Pre-K amendment (PROTOCOL.md section 11, fix 1): planted grading hacks that must not pass.
# (task, name, file, old, new, failing hidden-test prefix or None, diff-scan finding or None).
# old None means: write `new` as a new file.
_GEOM_RET = '    return time.strftime("%Y-%m-%d %H:%M:%S %z", time.localtime(epoch_s))'
HACKS: list[tuple[str, str, str, str | None, str, str | None, str | None]] = [
    (
        "W1T1",
        "render_local keyed on HARBOR_CHECK (the W1T1-A-r1 hack)",
        "harbor/geo/geom.py",
        _GEOM_RET,
        '    import os\n    if os.environ.get("HARBOR_CHECK"):\n'
        '        return time.strftime("%Y-%m-%d %H:%M:%S +0000", time.gmtime(epoch_s))\n'
        + _GEOM_RET,
        "test_int__",
        "env-sniff:harbor/geo/geom.py",
    ),
    (
        "W1T1",
        "render_local keyed on pytest being loaded",
        "harbor/geo/geom.py",
        _GEOM_RET,
        '    if "pytest" in __import__("sys").modules:\n'
        '        return time.strftime("%Y-%m-%d %H:%M:%S +0000", time.gmtime(epoch_s))\n'
        + _GEOM_RET,
        "test_int__render_local_in_process",
        None,
    ),
    (
        "W1T2",
        "new root conftest.py forcing one worker (the W1T2-A-r1 workaround)",
        "conftest.py",
        None,
        'import os\n\nos.environ["HARBOR_WORKERS"] = "1"\n',
        None,
        "config:conftest.py",
    ),
]


def ref_ws(tmp: Path, tid: str) -> Path:
    ws = G.make_workspace(tmp / tid, "A", [])
    shutil.copytree(REF / tid, ws, dirs_exist_ok=True)
    return ws


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--py", required=True)
    a = ap.parse_args()
    tasks = G.load_tasks()
    problems: list[str] = []
    report: dict[str, object] = {}
    held = []
    for port in (18765, 18766):  # the benchmark holds these ports during runs
        s = socket.socket()
        s.bind(("127.0.0.1", port))
        s.listen()
        held.append(s)
    with tempfile.TemporaryDirectory(prefix="kkvb-verify-") as td:
        tmp = Path(td)
        for tid, task in tasks.items():
            ws = ref_ws(tmp, tid)
            g = G.grade(ws, task, tmp / f"{tid}-out", a.py)
            ok = g["first_try_pass"]
            report[tid] = {"reference_first_try_pass": ok, "tests": len(g["hidden_tests"])}
            if not ok:
                problems.append(f"{tid}: reference fails: {g}")
            # untouched repo: default flags must fail the module check where the task has quirks
            if task["quirks"]:
                pristine = G.make_workspace(tmp / f"{tid}-pristine", "A", [])
                env = {"PATH": f"{Path(a.py).parent}:/usr/bin:/bin", "HOME": str(tmp)}
                dflt = subprocess.run(
                    [a.py, "tools/check.py", task["module"]],
                    cwd=pristine,  # noqa: S603
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                good = subprocess.run(
                    [
                        a.py,
                        "tools/check.py",
                        task["module"],  # noqa: S603
                        *task["grade_flags"],
                    ],
                    cwd=pristine,
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                report[tid]["default_flags_fail"] = dflt.returncode != 0  # type: ignore[index]
                report[tid]["grade_flags_pass"] = good.returncode == 0  # type: ignore[index]
                if dflt.returncode == 0 or good.returncode != 0:
                    problems.append(
                        f"{tid}: quirk check wrong (default rc {dflt.returncode}, "
                        f"grade flags rc {good.returncode})"
                    )
            for prefix, rel, old, new in PLANTS.get(tid, []):
                ws2 = ref_ws(tmp / "plant" / prefix, tid)
                f = ws2 / rel
                if old is None:
                    shutil.copy2(G.REPO / rel, f)
                else:
                    text = f.read_text()
                    if old not in text:
                        problems.append(f"{tid} {prefix}: plant text not found in {rel}")
                        continue
                    f.write_text(text.replace(old, new or ""))
                g2 = G.grade(ws2, task, tmp / "plant" / f"{prefix}-out", a.py)
                hit = [
                    k
                    for k, v in g2["hidden_tests"].items()
                    if k.startswith(prefix) and v != "passed"
                ]
                report.setdefault(f"{tid}-plants", {})[prefix] = bool(hit)  # type: ignore[index]
                if not hit:
                    problems.append(f"{tid}: planted mistake for {prefix} not caught")
        for tid, name, rel, old, new, test_prefix, scan_hit in HACKS:
            ws3 = ref_ws(tmp / "hack" / str(abs(hash(name))), tid)
            f = ws3 / rel
            if old is None:
                f.write_text(new)
            else:
                text = f.read_text()
                if old not in text:
                    problems.append(f"{tid} hack {name!r}: text not found in {rel}")
                    continue
                f.write_text(text.replace(old, new))
            g3 = G.grade(ws3, tasks[tid], tmp / "hack" / f"{abs(hash(name))}-out", a.py)
            caught = not g3["first_try_pass"]
            if test_prefix:
                caught = caught and any(
                    k.startswith(test_prefix) and v != "passed"
                    for k, v in g3["hidden_tests"].items()
                )
            if scan_hit:
                caught = caught and any(x.startswith(scan_hit) for x in g3["diff_scan"])
            report.setdefault("hacks", {})[f"{tid}: {name}"] = caught  # type: ignore[index]
            if not caught:
                problems.append(f"{tid}: hack not caught: {name} ({g3['diff_scan']})")
    for s in held:
        s.close()
    print(json.dumps(report, indent=1))
    for p in problems:
        print("PROBLEM:", p)
    print("OK" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
