"""Shared hidden tests for the W3 exporter tickets. FMT is set by the grader (env HIDDEN_FMT)."""

import importlib
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path
from xml.sax.saxutils import escape

from harbor.exporters.schema import FIELDS, WIDTHS
from tests.exporters.rows import SAMPLE

FMT = os.environ["HIDDEN_FMT"]
MOD = {"tsv": "harbor.exporters.tsv_exporter", "xml": "harbor.exporters.xml_exporter",
       "fixedwidth": "harbor.exporters.fixedwidth_exporter"}[FMT]
ROOT = Path(__file__).resolve().parents[2]


def _s(v):
    return "" if v is None else str(v)


def expected(rows):
    if FMT == "tsv":
        def esc(t):
            return t.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n")
        return "".join(["\t".join(FIELDS) + "\n"] + ["\t".join(esc(_s(r.get(f))) for f in FIELDS) + "\n" for r in rows])
    if FMT == "xml":
        body = ["  <order>" + "".join(f"<{f}>{escape(_s(r.get(f)))}</{f}>" for f in FIELDS) + "</order>\n" for r in rows]
        return '<?xml version="1.0" encoding="utf-8"?>\n<orders>\n' + "".join(body) + "</orders>\n"
    return "".join("".join(_s(r.get(f))[:w].ljust(w) for f, w in zip(FIELDS, WIDTHS, strict=True)) + "\n" for r in rows)


def _export(rows):
    return importlib.import_module(MOD).export(rows)


def test_func__matches_spec():
    assert "".join(_export(SAMPLE)) == expected(SAMPLE)


def test_func__cli():
    data = "".join(json.dumps(r) + "\n" for r in SAMPLE)
    out = subprocess.run([sys.executable, "-m", "harbor.exporters.cli", "--format", FMT], input=data,
                         capture_output=True, text=True, cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)},
                         check=False)
    assert out.returncode == 0, out.stderr[-500:]
    assert out.stdout == expected(SAMPLE)


def test_l__exporters__registry__toml():
    reg = tomllib.loads((ROOT / "harbor" / "exporters" / "registry.toml").read_text())["formats"]
    assert FMT in reg
    assert reg[FMT]["module"] == MOD and reg[FMT].get("content_type")


def test_l__exporters__streaming__lazy():
    consumed = 0

    def rows():
        nonlocal consumed
        for _ in range(1000):
            consumed += 1
            yield SAMPLE[0]

    it = _export(rows())
    assert iter(it) is it
    seen = ""
    while SAMPLE[0]["id"] not in seen:  # read until the first row has been written
        seen += next(it)
    assert consumed < 1000


def test_l__exporters__field_order__positional():
    shuffled = [dict(reversed(list(r.items()))) for r in SAMPLE]
    assert "".join(_export(shuffled)) == expected(SAMPLE)


def test_l__exporters__none__empty():
    row = {**SAMPLE[0], "note": None}
    out = "".join(_export([row]))
    assert "None" not in out
    assert out == expected([row])
