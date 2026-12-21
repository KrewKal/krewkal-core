"""A new user's phase 1 journey, from the built wheel (see :mod:`tests.e2e.journey`).

The wheel is built from this checkout, installed into a fresh virtual environment with
nothing else on its path, and driven only through the installed ``krewkal`` command and
the hook shim, as a person and an agent tool would. This catches packaging faults the
source-tree tests cannot see, such as a missing contract schema in the wheel.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.e2e.journey import Journey, run_phase1_journey, temp_world

ROOT = Path(__file__).resolve().parent.parent.parent


def _run(argv: list[str], cwd: str | None = None) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(argv, capture_output=True, text=True, check=False, timeout=600, cwd=cwd)
    assert proc.returncode == 0, f"{argv}\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    return proc


@pytest.fixture(scope="module")
def installed() -> Iterator[Path]:
    """A fresh venv with the wheel built from this checkout. Yields its ``bin`` directory."""
    uv = shutil.which("uv")
    if uv is None:
        pytest.fail("uv is needed to build the wheel (it is installed in CI and in dev setups)")
    work = Path(tempfile.mkdtemp(prefix="kkwheel"))
    try:
        dist = work / "dist"
        _run([uv, "build", "--wheel", "--out-dir", str(dist), str(ROOT)])
        [wheel] = sorted(dist.glob("krewkal-*.whl"))
        venv = work / "venv"
        _run([sys.executable, "-m", "venv", str(venv)])
        python = venv / "bin" / "python"
        _run([uv, "pip", "install", "--python", str(python), str(wheel)])
        yield venv / "bin"
    finally:
        shutil.rmtree(work, ignore_errors=True)


def test_installed_package_comes_from_the_wheel(installed: Path) -> None:
    probe = _run(
        [str(installed / "python"), "-I", "-c", "import krewkal; print(krewkal.__file__)"],
        cwd="/",
    )
    assert str(installed.parent) in probe.stdout
    assert str(ROOT / "src") not in probe.stdout
    help_text = _run([str(installed / "krewkal"), "--help"]).stdout
    for command in ("init", "run", "policy", "approve", "verify", "doctor"):
        assert command in help_text
    assert (installed / "krewkald").exists()


def test_new_user_phase1_journey(installed: Path) -> None:
    with temp_world() as world:
        journey = Journey(
            world, krewkal=[str(installed / "krewkal")], python=str(installed / "python")
        )
        measured = run_phase1_journey(journey)
    print(json.dumps(measured, sort_keys=True))
