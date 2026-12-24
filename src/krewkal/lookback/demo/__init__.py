"""Sample transcripts for ``krewkal lookback --demo`` (lookback.md section 1).

The files under ``claude/`` and ``kiro/`` follow the Claude Code and Kiro CLI layouts
that :mod:`krewkal.lookback.sources` reads. They are made up: a fictional ``shop-api``
repository in a fictional home directory, with fake credentials. Three kinds of marker
are filled in at read time:

- ``@@T-<minutes>@@``: a time that many minutes before now, so every call is inside the
  window whenever the demo runs;
- ``@@HOME@@``: :data:`DEMO_HOME`;
- ``@@FAKE_<NAME>@@``: a fake credential built here, so the package holds no
  token-shaped literal for a secret scanner to report.

Nothing is read from the user's own transcripts and nothing is written.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import datetime, timedelta
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any

from krewkal.lookback.sources import ScanStats, ToolCall, read_claude, read_kiro

DEMO_HOME = "/home/demo"
DEMO_SOURCES = ["claude_code", "kiro_cli"]
FAKES = {
    "@@FAKE_GITHUB@@": "ghp_" + "DEMOfakeTOKEN" * 3,
    "@@FAKE_AWS_ID@@": "AKIA" + "DEMOFAKEKEY2345Q",
    "@@FAKE_STRIPE@@": "sk_" + "live_" + "DEMOfakeKEYnotREAL42",
}
_TIME = re.compile(r"@@T-(\d+)@@")


def _fill(text: str, now: datetime) -> str:
    def when(m: re.Match[str]) -> str:
        moment = now - timedelta(minutes=int(m.group(1)))
        return moment.isoformat().replace("+00:00", "Z")

    text = _TIME.sub(when, text).replace("@@HOME@@", DEMO_HOME)
    for marker, value in FAKES.items():
        text = text.replace(marker, value)
    return text


def _lines(item: Traversable, now: datetime) -> list[bytes]:
    return [line.encode() + b"\n" for line in _fill(item.read_text("utf-8"), now).splitlines()]


def _walk(item: Traversable, rel: Path) -> list[tuple[Path, Traversable]]:
    found: list[tuple[Path, Traversable]] = []
    for child in sorted(item.iterdir(), key=lambda c: c.name):
        if child.is_dir():
            found += _walk(child, rel / child.name)
        elif child.name.endswith(".jsonl"):
            found.append((rel / child.name, child))
    return found


def scan_demo(emit: Callable[[ToolCall], object], *, since: datetime, now: datetime) -> ScanStats:
    """Hand every call in the bundled sample transcripts to ``emit``."""
    stats = ScanStats()
    root = files(__name__)
    for rel, item in _walk(root.joinpath("claude"), Path("claude")):
        before = stats.calls
        read_claude(rel, since, emit, stats, lines=_lines(item, now))
        stats.files += 1
        stats.sources["claude_code"] = stats.sources.get("claude_code", 0) + stats.calls - before
    kiro = root.joinpath("kiro")
    for rel, item in _walk(kiro, Path("kiro")):
        sidecar = kiro.joinpath(item.name.removesuffix(".jsonl") + ".json")
        meta: dict[str, Any] = json.loads(_fill(sidecar.read_text("utf-8"), now))
        before = stats.calls
        read_kiro(rel, since, emit, stats, lines=_lines(item, now), meta=meta)
        stats.files += 1
        stats.sources["kiro_cli"] = stats.sources.get("kiro_cli", 0) + stats.calls - before
    return stats
