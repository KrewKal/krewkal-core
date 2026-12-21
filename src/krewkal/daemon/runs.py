"""Run registry for the first daemon slice (docs/contracts/run.md).

Stores each run as ``$KREWKAL_HOME/runs/<run_id>/run.json`` (0600) and, while the run is
not terminal, its workspace root in ``runs/<run_id>/workspace`` so the hook shim can match
a per-run kill file to a hook's working directory without the daemon.

This is the interim store the presence, CLI and decision slices are built against. It is
replaced by the core run service and encrypted store when the phase 1 branches are
integrated; the method shapes here follow the run contract so that swap is mechanical.
Caps and the policy reference use the contract defaults (policy.md section 2.1); the task
file is read for its hash and title only.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from krewkal.core.errors import ApiError
from krewkal.core.ids import canonical_json, iso_ms, new_id, parse_ts, sha256_tag, task_id_for
from krewkal.core.paths import KrewkalHome, atomic_write

TERMINAL = frozenset({"killed", "expired", "ended"})
MAX_TASK_BYTES = 256 * 1024
DEFAULT_DURATION = "2h"
DEFAULT_CAPS: dict[str, int] = {
    "max_agents": 8,
    "max_subagent_spawns": 16,
    "max_posts_total": 2000,
    "max_posts_per_agent": 300,
    "max_tool_calls_total": 20000,
    "max_tool_calls_per_agent": 3000,
}
# Until policy apply is built, runs reference the built-in rules only, as version 1.
BUILTIN_POLICY_SHA256 = sha256_tag(
    canonical_json({"schema": "krewkal.policy/1", "policy_version": 1, "rules": []})
)

# (from states, to state, reasons that may cause it): run.md section 2.
_ALLOWED: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "paused": (
        frozenset({"active"}),
        frozenset(
            {
                "person_pause",
                "cap_reached",
                "drift_threshold",
                "policy_rule",
                "high_severity_detection",
                "heartbeat_gap",
            }
        ),
    ),
    "active": (frozenset({"paused"}), frozenset({"person_resume"})),
    "killed": (
        frozenset({"active", "paused"}),
        frozenset({"person_kill", "kill_file", "policy_rule", "high_severity_detection"}),
    ),
    "expired": (frozenset({"active", "paused"}), frozenset({"deadline"})),
    "ended": (frozenset({"active", "paused"}), frozenset({"person_end"})),
}


@dataclass(frozen=True)
class LoadedTask:
    """A task file read once at run start."""

    rel_path: str
    sha256: str
    format: str
    title: str


def load_task(workspace: Path, task_path: str) -> LoadedTask:
    """Read the task file inside ``workspace``. Raises ``task_invalid``."""
    candidate = Path(task_path)
    full = candidate if candidate.is_absolute() else workspace / candidate
    try:
        real = full.resolve(strict=True)
    except OSError as exc:
        raise ApiError("task_invalid", "Task file not found.", problems=["missing"]) from exc
    if not real.is_relative_to(workspace):
        raise ApiError("task_invalid", "Task file is outside the workspace.", problems=["scope"])
    if not real.is_file():
        raise ApiError("task_invalid", "Task file is not a regular file.", problems=["type"])
    raw = real.read_bytes()
    if len(raw) > MAX_TASK_BYTES:
        raise ApiError("task_invalid", "Task file is larger than 256 KiB.", problems=["size"])
    rel = real.relative_to(workspace).as_posix()
    title = ""
    for line in raw.decode("utf-8", "replace").splitlines():
        if line.startswith("# "):
            title = line[2:].strip()
            break
    if not title:
        title = real.name.split(".")[0] or rel
    title = title.encode("ascii", "replace").decode("ascii")[:200]
    fmt = "sop" if real.name.endswith(".sop.md") else "code_task"
    return LoadedTask(rel, sha256_tag(raw), fmt, title)


def _copy(run: dict[str, Any]) -> dict[str, Any]:
    """A deep copy of a JSON-shaped run."""
    copied: dict[str, Any] = json.loads(json.dumps(run))
    return copied


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


@dataclass
class RunRegistry:
    """Runs on disk under one KrewKal home. Thread-safe."""

    home: KrewkalHome
    _runs: dict[str, dict[str, Any]] = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock)

    def load(self) -> None:
        """Read every stored run."""
        with self._lock:
            self._runs.clear()
            if not self.home.runs_dir.is_dir():
                return
            for entry in sorted(self.home.runs_dir.iterdir()):
                path = entry / "run.json"
                if entry.name.startswith("run_") and path.is_file():
                    self._runs[entry.name] = json.loads(path.read_text(encoding="utf-8"))

    def _save(self, run: dict[str, Any]) -> None:
        run_dir = self.home.runs_dir / run["run_id"]
        run_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write(run_dir / "run.json", json.dumps(run, indent=2, sort_keys=True) + "\n")
        workspace_file = run_dir / "workspace"
        if run["state"] in TERMINAL:
            with contextlib.suppress(FileNotFoundError):
                workspace_file.unlink()
        else:
            atomic_write(workspace_file, run["workspace"]["root"] + "\n")
        self._runs[run["run_id"]] = run

    def get(self, run_id: str) -> dict[str, Any]:
        """A copy of one run. Raises ``run_not_found``."""
        with self._lock:
            run = self._runs.get(run_id)
            if run is None:
                raise ApiError("run_not_found", f"No run {run_id}.")
            return _copy(run)

    def all(self) -> list[dict[str, Any]]:
        """Copies of every run, oldest first."""
        with self._lock:
            return [_copy(r) for r in self._runs.values()]

    def for_cwd(self, cwd: str) -> dict[str, Any] | None:
        """The newest run whose workspace holds ``cwd``, ignoring ended runs."""
        with self._lock:
            found = [
                r
                for r in self._runs.values()
                if r["state"] != "ended" and _within(os.path.normpath(cwd), r["workspace"]["root"])
            ]
            if not found:
                return None
            newest = max(found, key=lambda r: (r["started_at"], r["run_id"]))
            return _copy(newest)

    def active_count(self) -> int:
        """Runs that are active or paused."""
        with self._lock:
            return sum(1 for r in self._runs.values() if r["state"] in ("active", "paused"))

    def check_can_start(self, workspace: str, task: LoadedTask) -> None:
        """``run_exists`` for a live run in the workspace or on the same task (X1)."""
        with self._lock:
            for run in self._runs.values():
                if run["state"] not in ("active", "paused"):
                    continue
                if run["workspace"]["root"] == workspace:
                    raise ApiError(
                        "run_exists", f"Run {run['run_id']} is already live in this workspace."
                    )
                if run["task"]["sha256"] == task.sha256:
                    raise ApiError(
                        "run_exists", f"Run {run['run_id']} is already live for this task."
                    )

    def create(  # noqa: PLR0913
        self,
        *,
        workspace: str,
        task: LoadedTask,
        os_user: str,
        uid: int,
        via: str,
        now: datetime,
    ) -> dict[str, Any]:
        """Create an active run. The caller has already passed the presence check."""
        with self._lock:
            self.check_can_start(workspace, task)
            stamp = iso_ms(now)
            run: dict[str, Any] = {
                "schema": "krewkal.run/1",
                "run_id": new_id("run", now),
                "workspace": {
                    "root": workspace,
                    "root_sha256": "sha256:" + hashlib.sha256(os.fsencode(workspace)).hexdigest(),
                },
                "task": {
                    "task_id": task_id_for(task.rel_path),
                    "path": task.rel_path,
                    "sha256": task.sha256,
                    "format": task.format,
                    "title": task.title,
                },
                "policy": {"sha256": BUILTIN_POLICY_SHA256, "policy_version": 1},
                "started_by": {
                    "os_user": os_user[:64] or str(uid),
                    "uid": uid,
                    "presence": "os_auth",
                    "via": via,
                },
                "started_at": stamp,
                "deadline": {
                    "at": iso_ms(now + timedelta(hours=2)),
                    "duration": DEFAULT_DURATION,
                },
                "caps": dict(DEFAULT_CAPS),
                "counters": {"agents": 0, "subagent_spawns": 0, "posts": 0, "tool_calls": 0},
                "state": "active",
                "state_changed_at": stamp,
                "state_reason": "started",
                "members": [],
            }
            self._save(run)
            return _copy(run)

    def transition(self, run_id: str, to: str, reason: str, now: datetime) -> dict[str, Any]:
        """Move a run; raises ``run_not_active`` when the contract does not allow it."""
        with self._lock:
            run = self._runs.get(run_id)
            if run is None:
                raise ApiError("run_not_found", f"No run {run_id}.")
            sources, reasons = _ALLOWED[to]
            if run["state"] not in sources or reason not in reasons:
                raise ApiError(
                    "run_not_active", f"Run {run_id} is {run['state']}.", state=run["state"]
                )
            updated = dict(run)
            updated["state"] = to
            updated["state_reason"] = reason
            updated["state_changed_at"] = iso_ms(now)
            self._save(updated)
            return _copy(updated)

    def expire_if_due(self, run_id: str, now: datetime) -> dict[str, Any]:
        """Apply the deadline lazily (run.md section 2)."""
        with self._lock:
            run = self.get(run_id)
            if run["state"] in ("active", "paused") and now >= parse_ts(run["deadline"]["at"]):
                return self.transition(run_id, "expired", "deadline", now)
            return run
