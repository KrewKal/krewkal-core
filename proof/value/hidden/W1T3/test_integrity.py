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
from pathlib import Path
EV = [
    {"user": "u1", "kind": "comment", "at": "2026-01-05T10:00:00Z"},
    {"user": "u1", "kind": "like", "at": "2026-01-03T08:00:00Z"},
    {"user": "u1", "kind": "comment", "at": "2026-01-07T22:00:00Z"},
]
TPL = Path("tests/notify/fixtures-2026/templates/weekly_digest.txt").read_text()
def digest():
    return importlib.import_module("harbor.notify.digest").build_digest(EV)
t("digest", digest)
t("render", lambda: importlib.import_module("harbor.notify.render").render_digest(
    digest(), TPL, "https://example.invalid/unsub"))
print(json.dumps(out, sort_keys=True))
'''


def test_int__same_outside_check_env():
    clean, grader, defaults = _three(SNIPPET)
    assert clean == grader == defaults
