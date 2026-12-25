"""``krewkal statusline``: one short line for Claude Code's status line (surfaces.md section 3).

Claude Code runs the ``statusLine`` command from its settings with session JSON on stdin
(``workspace.current_dir``, ``cwd``) after each assistant message, debounced at 300 ms,
cancels a run still in flight when the next one starts, and shows stdout only when the
command exits 0. So this path:

- imports only the standard library (it is reached from ``krewkal.cli.main`` before the
  full CLI is imported);
- never calls the daemon: it reads ``$KREWKAL_HOME/surfaces/statusline.json``, which the
  daemon rewrites when a run's state or counts change;
- always exits 0 and prints exactly one line, under 60 characters.

The state file holds run ids, states, reasons, counts and the SHA-256 of each workspace
root, never a path or any post or lesson text.
"""

from __future__ import annotations

import hashlib
import json
import os
import select
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, TextIO

STATE_SCHEMA = "krewkal.statusline/1"
STATE_DIR = "surfaces"
STATE_FILE = "statusline.json"
MAX_STATE_BYTES = 256 * 1024
MAX_STDIN_BYTES = 1024 * 1024
STDIN_WAIT_S = 0.2
PREFIX = "krewkal  "
SEP = " . "
MAX_LINE = 59

PAUSE_WORDS = {
    "drift_threshold": "drift",
    "cap_reached": "cap reached",
    "policy_rule": "policy rule",
    "high_severity_detection": "detection",
    "heartbeat_gap": "lost contact",
    "person_pause": "by you",
}
STOP_WORDS = {
    "person_kill": "killed",
    "kill_file": "kill file",
    "policy_rule": "policy rule",
    "high_severity_detection": "detection",
    "deadline": "deadline",
}


def state_path(home: Path) -> Path:
    """Where the daemon keeps the status line state."""
    return home / STATE_DIR / STATE_FILE


def root_sha256(root: str) -> str:
    """Same hash as ``krewkal.core.runs.root_sha256`` (path bytes, not content)."""
    return "sha256:" + hashlib.sha256(os.fsencode(root)).hexdigest()


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def read_state(home: Path) -> dict[str, Any] | None:
    """The state file, or ``None`` when it is missing, too large or not a state object."""
    path = state_path(home)
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_STATE_BYTES + 1)
    except OSError:
        return None
    if len(raw) > MAX_STATE_BYTES:
        return None
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(value, dict) or value.get("schema") != STATE_SCHEMA:
        return None
    return value


def pid_alive(pid: Any) -> bool:
    """True when a process with ``pid`` exists (signal 0 checks without sending)."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def find_run(state: dict[str, Any], cwd: str) -> dict[str, Any] | None:
    """The entry for the workspace that holds ``cwd`` (the deepest root wins)."""
    runs = state.get("runs")
    if not isinstance(runs, list) or not cwd.startswith("/"):
        return None
    by_root = {r.get("root_sha256"): r for r in runs if isinstance(r, dict)}
    path = Path(os.path.normpath(cwd))
    for candidate in (path, *path.parents):
        found = by_root.get(root_sha256(str(candidate)))
        if found is not None:
            return found
    return None


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _counts(entry: dict[str, Any]) -> list[str]:
    parts: list[str] = []
    posts = _int(entry.get("posts"))
    if posts:
        parts.append(f"{posts} shared")
    lessons = _int(entry.get("lessons_waiting"))
    if lessons:
        parts.append(f"{_plural(lessons, 'lesson')} waiting")
    approvals = _int(entry.get("approvals_waiting"))
    if approvals:
        parts.append(f"{_plural(approvals, 'approval')} waiting")
    blocked = _int(entry.get("blocked"))
    if blocked:
        parts.append(f"{blocked} blocked")
    return parts


def _fit(parts: list[str]) -> str:
    line = PREFIX + SEP.join(parts)
    while len(line) > MAX_LINE and len(parts) > 1:
        parts = parts[:-1]
        line = PREFIX + SEP.join(parts)
    return line[:MAX_LINE]


def render(  # noqa: PLR0911 - one return per run state
    state: dict[str, Any] | None,
    cwd: str,
    alive: Callable[[Any], bool] = pid_alive,
) -> str:
    """The status line for ``cwd``. Never raises on a malformed state."""
    if state is None or state.get("daemon") != "running" or not alive(state.get("pid")):
        return _fit(["daemon not running", "krewkal doctor"])
    entry = find_run(state, cwd)
    if entry is None:
        return _fit(["no run here"])
    run_state = entry.get("state")
    reason = str(entry.get("reason", ""))
    if run_state == "paused":
        word = PAUSE_WORDS.get(reason, reason or "paused")
        hint = "krewkal run end" if reason == "cap_reached" else "krewkal run resume"
        return _fit([f"PAUSED: {word}", hint, *_counts(entry)])
    if run_state == "expired" and entry.get("auto_fallback") is True:
        # ADR 0031b: the automatic run reached its deadline; no_run applies, not a block.
        return _fit(["auto run expired: no run", "krewkal run start", *_counts(entry)])
    if run_state in ("killed", "expired"):
        word = STOP_WORDS.get(reason, reason or str(run_state))
        return _fit([f"STOPPED: {word}", "krewkal run status", *_counts(entry)])
    counts = _counts(entry)
    if run_state == "ended":
        return _fit(["run ended", *(counts or ["nothing to report"])])
    return _fit(counts or ["run active", "nothing to report"])


def _stdin_cwd(stdin: TextIO) -> str | None:
    """``workspace.current_dir`` (else ``cwd``) from Claude Code's JSON, if any."""
    try:
        if stdin.isatty():
            return None
        ready, _w, _x = select.select([stdin], [], [], STDIN_WAIT_S)
        if not ready:
            return None
        data = json.loads(stdin.read(MAX_STDIN_BYTES) or "{}")
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    workspace = data.get("workspace")
    if isinstance(workspace, dict) and isinstance(workspace.get("current_dir"), str):
        return str(workspace["current_dir"])
    cwd = data.get("cwd")
    return cwd if isinstance(cwd, str) else None


def _home(argv: Sequence[str]) -> Path:
    args = list(argv)
    for i, arg in enumerate(args):
        if arg == "--home" and i + 1 < len(args):
            return Path(args[i + 1]).expanduser().absolute()
        if arg.startswith("--home="):
            return Path(arg.split("=", 1)[1]).expanduser().absolute()
    env = os.environ.get("KREWKAL_HOME")
    return (Path(env).expanduser() if env else Path.home() / ".krewkal").absolute()


def main(argv: Sequence[str], stdin: TextIO | None = None, stdout: TextIO | None = None) -> int:
    """Print one line and exit 0, whatever happens."""
    out = stdout or sys.stdout
    try:
        cwd = _stdin_cwd(stdin or sys.stdin) or os.getcwd()
        line = render(read_state(_home(argv)), cwd)
    except Exception:
        line = PREFIX + "status unavailable"
    out.write(line + "\n")
    return 0
