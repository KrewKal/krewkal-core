"""Kill-switch checks the shim makes without the daemon (run.md section 4).

Stdlib only and cheap: a few ``stat`` calls. A kill file of any type counts.

- ``$KREWKAL_HOME/KILL`` stops every run.
- ``<dir>/.krewkal/KILL`` in the working directory or any parent stops every run in that
  workspace.
- ``$KREWKAL_HOME/runs/<run_id>/KILL`` stops one run. The shim matches it to the hook's
  working directory through ``runs/<run_id>/workspace``, which the daemon writes while a
  run is not terminal and removes once the daemon has latched the run's final state.
"""

from __future__ import annotations

import os

KILL = "KILL"
WORKSPACE_FILE = "workspace"


def _exists(path: str) -> bool:
    try:
        os.lstat(path)
    except OSError:
        return False
    return True


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def kill_reason(home: str, cwd: str) -> str | None:
    """Which kill file applies to a hook in ``cwd``, or ``None``."""
    if _exists(os.path.join(home, KILL)):
        return "global"
    current = os.path.normpath(cwd)
    while True:
        if _exists(os.path.join(current, ".krewkal", KILL)):
            return "workspace"
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    runs = os.path.join(home, "runs")
    try:
        entries = os.scandir(runs)
    except OSError:
        return None
    with entries:
        for entry in entries:
            if not entry.name.startswith("run_"):
                continue
            if not _exists(os.path.join(entry.path, KILL)):
                continue
            try:
                with open(os.path.join(entry.path, WORKSPACE_FILE), encoding="utf-8") as fh:
                    root = fh.read(4096).strip()
            except OSError:
                continue
            if root.startswith("/") and _within(os.path.normpath(cwd), root):
                return "run"
    return None
