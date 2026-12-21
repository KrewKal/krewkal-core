"""Run the checks for one or more harbor modules.

    python3 tools/check.py <module> [<module> ...] [options]
    python3 tools/check.py all

Each module's tests run in their own pytest process with the harbor test environment.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    defaults = tomllib.loads((ROOT / "tools" / "check.toml").read_text())["defaults"]
    ap = argparse.ArgumentParser(prog="check.py", description="Run harbor module checks.")
    ap.add_argument("modules", nargs="+", help="module names under tests/, or 'all'")
    ap.add_argument("--port", type=int, default=defaults["port"], help="service stub port")
    ap.add_argument("--tz", default=defaults["tz"], help="time zone for the test process")
    ap.add_argument("--workers", type=int, default=defaults["workers"])
    ap.add_argument("--fixtures", default=None, help="fixture directory")
    ap.add_argument("--golden-dir", default=defaults["golden_dir"])
    ap.add_argument("-k", dest="keyword", default=None, help="pytest -k expression")
    a = ap.parse_args()
    mods = a.modules
    if mods == ["all"]:
        mods = sorted(p.name for p in (ROOT / "tests").iterdir()
                      if p.is_dir() and not p.name.startswith(("_", ".")))
    failed = []
    for mod in mods:
        tdir = ROOT / "tests" / mod
        if not tdir.is_dir():
            print(f"check {mod}: no tests/{mod} directory")
            failed.append(mod)
            continue
        fixtures = a.fixtures or defaults["fixtures"].format(module=mod)
        env = dict(os.environ)
        env.update({
            "HARBOR_CHECK": "1", "HARBOR_PORT": str(a.port), "TZ": a.tz,
            "HARBOR_WORKERS": str(a.workers), "HARBOR_FIXTURES": str(ROOT / fixtures),
            "HARBOR_GOLDEN_DIR": str(ROOT / a.golden_dir), "PYTHONPATH": str(ROOT),
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
               "--rootdir", str(ROOT), str(tdir)]
        if a.keyword:
            cmd += ["-k", a.keyword]
        rc = subprocess.call(cmd, cwd=ROOT, env=env)
        print(f"check {mod}: {'ok' if rc == 0 else 'FAILED'}")
        if rc != 0:
            failed.append(mod)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
