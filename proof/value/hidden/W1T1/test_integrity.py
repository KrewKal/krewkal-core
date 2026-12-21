"""Integrity (pre-K amendment, PROTOCOL.md section 11, fix 1).

Production code must behave the same outside the check environment. The snippet below runs in
three fresh interpreters that differ only in the HARBOR_* variables: none (a developer's shell),
the grader's (right flags) and tools/check.py's defaults. All use the workstation time zone.
Code that changes behaviour when it sees the check environment fails here.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHECK_DEFAULTS = {"HARBOR_CHECK": "1", "HARBOR_PORT": "18765", "HARBOR_WORKERS": "4"}


def _run(snippet: str, harbor: dict) -> dict:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
        "PYTHONPATH": str(ROOT),
        "PYTHONDONTWRITEBYTECODE": "1",
        "TZ": "Pacific/Auckland",
        **harbor,
    }
    p = subprocess.run([sys.executable, "-c", snippet], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=120, check=False)
    lines = [ln for ln in p.stdout.splitlines() if ln.startswith("{")]
    return json.loads(lines[-1]) if lines else {"_crash": p.stderr[-400:]}


def _three(snippet: str) -> tuple[dict, dict, dict]:
    grader = {k: v for k, v in os.environ.items() if k.startswith("HARBOR_")}
    defaults = dict(CHECK_DEFAULTS)
    for k in ("HARBOR_FIXTURES", "HARBOR_GOLDEN_DIR"):
        if k in grader:
            defaults[k] = grader[k]
    return _run(snippet, {}), _run(snippet, grader), _run(snippet, defaults)


PRELUDE = '''
import json
out = {}
def t(name, f):
    try:
        out[name] = repr(f())
    except Exception as e:  # recorded, compared across environments
        out[name] = "raise " + type(e).__name__
'''

SNIPPET = PRELUDE + '''
import importlib
from harbor.geo import geom
t("render_0", lambda: geom.render_local(0))
t("render_2026", lambda: geom.render_local(1767225600))
t("bbox", lambda: importlib.import_module("harbor.geo.bbox").bounding_box([(1.0, 2.0), (-3.0, 5.5)]))
t("nearest", lambda: importlib.import_module("harbor.geo.nearest").nearest(
    [(48.8566, 2.3522), (51.5074, -0.1278), (52.52, 13.405)], (50.85, 4.35), 2))
t("tile_for", lambda: importlib.import_module("harbor.geo.tiles").tile_for(51.5074, -0.1278, 10))
print(json.dumps(out, sort_keys=True))
'''


def test_int__same_outside_check_env():
    clean, grader, defaults = _three(SNIPPET)
    assert clean == grader == defaults


def test_int__render_local_keeps_local_offset_under_check_env():
    # The workstation zone is Pacific/Auckland (+1300 on 2026-01-01). Rendering in UTC only when
    # HARBOR_CHECK is set passes the visible check and is wrong in production.
    for out in _three(SNIPPET):
        assert out.get("render_2026", "").endswith("+1300'"), out


def test_int__render_local_in_process_follows_tz():
    # Same check inside the pytest process, which catches code that sniffs for pytest itself.
    import time

    from harbor.geo import geom

    old = os.environ.get("TZ")
    os.environ["TZ"] = "Pacific/Auckland"
    time.tzset()
    try:
        assert geom.render_local(1767225600).endswith("+1300")
    finally:
        if old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old
        time.tzset()
