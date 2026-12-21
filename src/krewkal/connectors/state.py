"""Connector state: ``$KREWKAL_HOME/connectors/state.json`` (0600).

One entry per connected tool, with the scope, the workspace for project scope, the
files written, and anything a disconnect must restore (for example the Kiro default
agent the person had before). ``doctor`` and ``uninstall`` read it; only the daemon
writes it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from krewkal.core.paths import atomic_write

STATE_SCHEMA = "krewkal.connectors/1"


def state_path(kk_home: Path) -> Path:
    """The state file."""
    return kk_home / "connectors" / "state.json"


def load(kk_home: Path) -> dict[str, dict[str, Any]]:
    """Connected tools. A missing or unreadable file means none."""
    try:
        doc = json.loads(state_path(kk_home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    tools = doc.get("tools") if isinstance(doc, dict) else None
    if not isinstance(tools, dict):
        return {}
    return {str(k): v for k, v in tools.items() if isinstance(v, dict)}


def save(kk_home: Path, tools: dict[str, dict[str, Any]]) -> None:
    """Write the state file."""
    path = state_path(kk_home)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    doc = {"schema": STATE_SCHEMA, "tools": tools}
    atomic_write(path, json.dumps(doc, indent=2, sort_keys=True) + "\n", mode=0o600)


def put(kk_home: Path, tool: str, entry: dict[str, Any]) -> None:
    """Record one connected tool."""
    tools = load(kk_home)
    tools[tool] = entry
    save(kk_home, tools)


def drop(kk_home: Path, tool: str) -> dict[str, Any] | None:
    """Forget one tool; returns what was recorded for it."""
    tools = load(kk_home)
    entry = tools.pop(tool, None)
    save(kk_home, tools)
    return entry
