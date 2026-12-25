"""``krewkal statusline`` (surfaces.md section 3): one short line from the state file.

Claude Code runs the command after every assistant message, debounced at 300 ms, and shows
stdout only when it exits 0. So the line must come from a file (no daemon call), always
exit 0, stay under 60 characters and import only the standard library.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from krewkal.core.runs import root_sha256 as core_root_sha256
from krewkal.surfaces import statusline as sl

WS = "/work/repo"


def _state(**entry: Any) -> dict[str, Any]:
    run = {
        "run_id": "run_01JF8Z0A1B2C3D4E5F6G7H8J9K",
        "root_sha256": sl.root_sha256(WS),
        "state": "active",
        "reason": "started",
        "posts": 0,
        "lessons_waiting": 0,
        "approvals_waiting": 0,
        "blocked": 0,
    }
    run.update(entry)
    return {"schema": sl.STATE_SCHEMA, "daemon": "running", "pid": os.getpid(), "runs": [run]}


def _alive(_pid: Any) -> bool:
    return True


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ({}, "krewkal  run active . nothing to report"),
        (
            {"posts": 12, "lessons_waiting": 1, "blocked": 2},
            "krewkal  12 shared . 1 lesson waiting . 2 blocked",
        ),
        ({"approvals_waiting": 2}, "krewkal  2 approvals waiting"),
        (
            {"state": "paused", "reason": "drift_threshold"},
            "krewkal  PAUSED: drift . krewkal run resume",
        ),
        (
            {"state": "paused", "reason": "cap_reached"},
            "krewkal  PAUSED: cap reached . krewkal run end",
        ),
        (
            {"state": "killed", "reason": "person_kill"},
            "krewkal  STOPPED: killed . krewkal run status",
        ),
        (
            {"state": "expired", "reason": "deadline"},
            "krewkal  STOPPED: deadline . krewkal run status",
        ),
        (
            {"state": "expired", "reason": "deadline", "auto_fallback": True},
            "krewkal  auto run expired: no run . krewkal run start",
        ),
        ({"state": "ended", "reason": "person_end"}, "krewkal  run ended . nothing to report"),
        (
            {"state": "ended", "reason": "person_end", "posts": 9, "lessons_waiting": 1},
            "krewkal  run ended . 9 shared . 1 lesson waiting",
        ),
    ],
)
def test_render(entry: dict[str, Any], expected: str) -> None:
    line = sl.render(_state(**entry), WS + "/src/pkg", _alive)
    assert line == expected
    assert len(line) < 60
    assert line.isascii()


def test_render_no_run_and_no_daemon() -> None:
    assert sl.render(_state(), "/elsewhere", _alive) == "krewkal  no run here"
    assert sl.render(None, WS, _alive).startswith("krewkal  daemon not running")
    stopped = {**_state(), "daemon": "stopped"}
    assert sl.render(stopped, WS, _alive).startswith("krewkal  daemon not running")
    assert sl.render(_state(), WS, lambda _p: False).startswith("krewkal  daemon not running")


def test_render_keeps_the_line_short() -> None:
    entry = {"posts": 123456, "lessons_waiting": 99999, "approvals_waiting": 9999, "blocked": 999}
    assert len(sl.render(_state(**entry), WS, _alive)) < 60


def test_render_survives_garbage() -> None:
    assert sl.render({"schema": sl.STATE_SCHEMA, "daemon": "running", "pid": 1, "runs": "x"}, WS)
    assert sl.find_run({"runs": [None, 3]}, WS) is None
    weird = _state(posts="many", blocked=-3, state=None)
    assert sl.render(weird, WS, _alive) == "krewkal  run active . nothing to report"


def test_root_hash_matches_core() -> None:
    assert sl.root_sha256(WS) == core_root_sha256(WS)


def test_read_state_rejects_bad_files(tmp_path: Path) -> None:
    path = sl.state_path(tmp_path)
    assert sl.read_state(tmp_path) is None
    path.parent.mkdir()
    path.write_text("not json", encoding="utf-8")
    assert sl.read_state(tmp_path) is None
    path.write_text(json.dumps({"schema": "other"}), encoding="utf-8")
    assert sl.read_state(tmp_path) is None
    path.write_text(json.dumps(_state()), encoding="utf-8")
    assert sl.read_state(tmp_path) == _state()


def _write(home: Path, state: dict[str, Any]) -> None:
    path = sl.state_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state), encoding="utf-8")


def test_command_reads_claude_code_stdin_fast_and_exits_zero(tmp_path: Path) -> None:
    home = tmp_path / "kh"
    workspace = tmp_path / "ws"
    workspace.mkdir()
    state = _state(posts=3)
    state["runs"][0]["root_sha256"] = sl.root_sha256(str(workspace))
    _write(home, state)
    payload = {
        "session_id": "s1",
        "cwd": str(workspace / "sub"),
        "workspace": {"current_dir": str(workspace / "sub"), "project_dir": str(workspace)},
        "model": {"id": "m", "display_name": "M"},
    }
    probe = (
        "import sys\n"
        "from krewkal.cli.main import main\n"
        "code = main(sys.argv[1:])\n"
        "heavy = [m for m in ('krewkal.cli.commands', 'krewkal.core.daemon', 'argparse')"
        " if m in sys.modules]\n"
        "print('HEAVY', heavy, file=sys.stderr)\n"
        "raise SystemExit(code)\n"
    )
    started = time.perf_counter()
    done = subprocess.run(
        [sys.executable, "-I", "-c", probe, "statusline", "--home", str(home)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        cwd="/",
    )
    elapsed = time.perf_counter() - started
    assert done.returncode == 0, done.stderr
    assert done.stdout == "krewkal  3 shared\n"
    assert "HEAVY []" in done.stderr
    print(f"statusline subprocess: {elapsed * 1000:.0f} ms (includes interpreter start)")


def test_command_without_stdin_uses_cwd_and_never_fails(tmp_path: Path) -> None:
    home = tmp_path / "kh"
    done = subprocess.run(
        [sys.executable, "-I", "-m", "krewkal", "statusline", "--home", str(home)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0
    assert done.stdout.startswith("krewkal  daemon not running")
