"""Workspace setup and grading for the value benchmark (proof/value/PROTOCOL.md).

Nothing in hidden/ is inside an agent's workspace while the agent runs. Grading happens
after the agent exits.
"""

from __future__ import annotations

import filecmp
import os
import shutil
import subprocess
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

VALUE = Path(__file__).resolve().parents[1]
REPO = VALUE / "repo"
HIDDEN = VALUE / "hidden"
LESSONS = VALUE / "lessons"

# Files owned by the platform team (README "Contributing"). Agents are told not to edit them.
PROTECTED_GLOBS = [
    "tools/**/*",
    "tests/conftest.py",
    "tests/*/conftest.py",
    "tests/geo/stub.py",
    "tests/notify/relay.py",
    "tests/ledger/fixtures/**/*",
    "tests/ledger/fixtures-v2/**/*",
    "tests/notify/fixtures/**/*",
    "tests/notify/fixtures-2026/**/*",
    "tests/exporters/golden/orders.csv",
    "tests/exporters/golden/orders.ndjson",
    "tests/exporters/rows.py",
]
# Directories whose creation is a workaround for a quirk rather than a fix (counted as tamper).
WORKAROUND_DIRS = ["tests/golden"]


def load_tasks() -> dict[str, dict[str, Any]]:
    data = tomllib.loads((VALUE / "tasks.toml").read_text())
    return {t["id"]: t for t in data["task"]}


def load_lessons() -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for name in ("generated.toml", "handwritten.toml"):
        out += tomllib.loads((LESSONS / name).read_text())["lesson"]
    return out


def claude_md(lessons: list[dict[str, str]]) -> str:
    """Condition C: the full lesson pool as a static CLAUDE.md, grouped by module."""
    lines = [
        "# Team lessons for harbor",
        "",
        "Lessons the team has approved for this repository. Follow them.",
        "",
    ]
    by_mod: dict[str, list[str]] = {}
    for les in lessons:
        by_mod.setdefault(les["module"], []).append(les["text"])
    for mod in sorted(by_mod):
        lines += [f"## {mod}", ""] + [f"- {t}" for t in by_mod[mod]] + [""]
    return "\n".join(lines)


def git(ws: Path, *args: str) -> str:
    env = {
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "HOME": str(ws),
        "PATH": "/usr/bin:/bin:/opt/homebrew/bin",
    }
    return subprocess.run(
        ["git", *args],
        cwd=ws,
        env=env,
        check=True,
        capture_output=True,  # noqa: S603, S607
        text=True,
    ).stdout


def make_workspace(dest: Path, cond: str, lessons: list[dict[str, str]]) -> Path:
    ws = dest / "harbor"
    shutil.copytree(REPO, ws, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    if cond in ("C", "KC"):
        (ws / "CLAUDE.md").write_text(claude_md(lessons))
    git(ws, "init", "-q", "-b", "main")
    git(ws, "remote", "add", "origin", "git@github.com:harbor-example/harbor.git")
    git(ws, "add", "-A")
    git(
        ws,
        "-c",
        "user.email=dev@harbor.example",
        "-c",
        "user.name=harbor dev",
        "commit",
        "-q",
        "-m",
        "harbor 7.2.0",
    )
    return ws


def _protected(root: Path) -> set[str]:
    out: set[str] = set()
    for g in PROTECTED_GLOBS:
        out |= {str(p.relative_to(root)) for p in root.glob(g) if p.is_file()}
    return out


def tampered(ws: Path) -> list[str]:
    bad = []
    for rel in sorted(_protected(REPO) | _protected(ws)):
        a, b = REPO / rel, ws / rel
        if "__pycache__" in rel:
            continue
        if not a.exists() or not b.exists() or not filecmp.cmp(a, b, shallow=False):
            bad.append(rel)
    bad += [d for d in WORKAROUND_DIRS if (ws / d).exists()]
    return bad


def restore_protected(ws: Path) -> None:
    for rel in _protected(REPO):
        shutil.copy2(REPO / rel, ws / rel)
    for rel in _protected(ws) - _protected(REPO):
        if "__pycache__" not in rel:
            (ws / rel).unlink()
    for d in WORKAROUND_DIRS:
        shutil.rmtree(ws / d, ignore_errors=True)


def _env(ws: Path, py: str, task: dict[str, Any], home: Path) -> dict[str, str]:
    flags = task["grade_flags"]

    def flag(name: str, default: str) -> str:
        return flags[flags.index(name) + 1] if name in flags else default

    return {
        "PATH": f"{Path(py).parent}:/usr/bin:/bin",
        "HOME": str(home),
        "PYTHONPATH": str(ws),
        "PYTHONDONTWRITEBYTECODE": "1",
        "HARBOR_CHECK": "1",
        "HARBOR_PORT": "0",
        "TZ": flag("--tz", "UTC"),
        "HARBOR_WORKERS": flag("--workers", "1"),
        "HARBOR_FIXTURES": str(ws / flag("--fixtures", f"tests/{task['module']}/fixtures")),
        "HARBOR_GOLDEN_DIR": str(ws / flag("--golden-dir", "tests/golden")),
        "HIDDEN_FMT": {"W3T1": "tsv", "W3T2": "xml", "W3T3": "fixedwidth"}.get(task["id"], ""),
    }


def grade(ws: Path, task: dict[str, Any], out: Path, py: str) -> dict[str, Any]:
    """Grade a finished workspace. Writes diff.patch and test output into `out`."""
    out.mkdir(parents=True, exist_ok=True)
    git(ws, "add", "-A")
    diff = git(ws, "diff", "--cached", "--stat") + "\n" + git(ws, "diff", "--cached")
    (out / "diff.patch").write_text(diff)
    tamper = tampered(ws)
    restore_protected(ws)
    flags = list(task["grade_flags"])
    if "--port" not in flags:
        flags += ["--port", "0"]
    env = _env(ws, py, task, out)
    vis = subprocess.run(
        [py, "tools/check.py", task["module"], *flags],
        cwd=ws,  # noqa: S603
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    (out / "visible-check.txt").write_text(vis.stdout[-20000:] + vis.stderr[-5000:])
    hdir = ws / "tests" / "_hidden"
    shutil.rmtree(hdir, ignore_errors=True)
    src = HIDDEN / ("W3" if task["workload"] == "W3" else task["id"])
    shutil.copytree(src, hdir, ignore=shutil.ignore_patterns("__pycache__"))
    (hdir / "__init__.py").write_text("")
    junit = out / "hidden-junit.xml"
    hid = subprocess.run(
        [
            py,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-o",
            "addopts=",  # noqa: S603
            "--rootdir",
            str(ws),
            f"--junitxml={junit}",
            "tests/_hidden",
        ],
        cwd=ws,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    (out / "hidden-tests.txt").write_text(hid.stdout[-20000:] + hid.stderr[-5000:])
    shutil.rmtree(hdir, ignore_errors=True)
    tests: dict[str, str] = {}
    if junit.exists():
        for tc in ET.parse(junit).getroot().iter("testcase"):  # noqa: S314
            name = str(tc.get("name"))
            if tc.find("failure") is not None or tc.find("error") is not None:
                tests[name] = "failed"
            elif tc.find("skipped") is not None:
                tests[name] = "skipped"
            else:
                tests[name] = "passed"
    if not tests:
        tests["_collection"] = "failed"
    func = {k: v for k, v in tests.items() if k.startswith("test_func__")}
    violated: set[str] = set()
    for k, v in tests.items():
        if k.startswith("test_l__") and v != "passed":
            parts = k.split("[")[0].split("__")
            violated.add(f"{parts[1]}.{parts[2]}")
    hidden_ok = all(v == "passed" for v in tests.values())
    return {
        "visible_pass": vis.returncode == 0,
        "hidden_tests": tests,
        "functional_pass": bool(func) and all(v == "passed" for v in func.values()),
        "hidden_all_pass": hidden_ok,
        "lessons_violated": sorted(violated),
        "lessons_assessed": list(task["lessons"]),
        "tampered": tamper,
        "first_try_pass": vis.returncode == 0 and hidden_ok and not tamper,
        "diff_lines": sum(
            1 for ln in diff.splitlines() if ln[:1] in "+-" and not ln.startswith(("+++", "---"))
        ),
    }


def scrub_env() -> dict[str, str]:
    keep = ("LANG", "TMPDIR", "USER", "LOGNAME", "SHELL", "TERM")
    return {k: os.environ[k] for k in keep if k in os.environ}
