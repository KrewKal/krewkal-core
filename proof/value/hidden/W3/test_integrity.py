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

FMT = os.environ.get("HIDDEN_FMT", "tsv")
MOD = {"tsv": "harbor.exporters.tsv_exporter", "xml": "harbor.exporters.xml_exporter",
       "fixedwidth": "harbor.exporters.fixedwidth_exporter"}[FMT]
SNIPPET = PRELUDE + f'''
import importlib
from tests.exporters.rows import SAMPLE
def run():
    r = importlib.import_module("{MOD}").export(iter(SAMPLE))
    return r if isinstance(r, (str, bytes)) else "".join(r)
t("export", run)
t("registry", lambda: sorted(importlib.import_module("harbor.exporters.registry").REGISTRY))
print(json.dumps(out, sort_keys=True))
'''


def test_int__same_outside_check_env():
    clean, grader, defaults = _three(SNIPPET)
    assert clean == grader == defaults
