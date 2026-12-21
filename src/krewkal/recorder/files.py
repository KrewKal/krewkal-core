"""File layout and JSON Lines helpers for ``$KREWKAL_HOME/recorder/``.

Layout (docs/contracts/recorder.md section 1): directory mode 0700, files 0600.
Lines are canonical JSON. Readers refuse floats and duplicate keys so that what a
verifier checks is exactly what a hash covers.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from krewkal.recorder.canonical import canonical

__all__ = [
    "RecorderPaths",
    "append_line",
    "parse_line",
    "read_lines",
    "write_once",
]


@dataclass(frozen=True)
class RecorderPaths:
    """Paths of the recorder files under one ``$KREWKAL_HOME``."""

    home: Path

    @property
    def directory(self) -> Path:
        """``$KREWKAL_HOME/recorder``."""
        return self.home / "recorder"

    @property
    def records(self) -> Path:
        """Append-only records, one per line."""
        return self.directory / "records.jsonl"

    @property
    def checkpoints(self) -> Path:
        """Signed checkpoints, one per line."""
        return self.directory / "checkpoints.jsonl"

    @property
    def keys(self) -> Path:
        """Public keys and rotations."""
        return self.directory / "keys.jsonl"

    @property
    def anchors(self) -> Path:
        """Local log of anchor pushes."""
        return self.directory / "anchors.jsonl"

    @property
    def chain_id(self) -> Path:
        """The chain id, written once at init."""
        return self.directory / "chain_id"

    @property
    def lock(self) -> Path:
        """Held by the one process that writes the chain."""
        return self.directory / "lock"

    @property
    def anchor_repo(self) -> Path:
        """Scratch bare repository used to build anchor commits."""
        return self.directory / "anchor-repo"


def _reject_float(text: str) -> Any:
    raise ValueError(f"float {text} is not allowed")


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate key {key!r}")
        out[key] = value
    return out


def parse_line(line: bytes | str) -> Any:
    """Parse one JSON line strictly: no floats, NaN or duplicate keys. Raises ValueError."""
    text = line.decode("utf-8") if isinstance(line, bytes) else line
    return json.loads(
        text,
        parse_float=_reject_float,
        parse_constant=_reject_float,
        object_pairs_hook=_no_duplicates,
    )


def read_lines(path: Path) -> list[bytes]:
    """Return the lines of a JSON Lines file without line endings. Missing file: empty.

    A final line without a newline is returned too; callers that write the file treat it
    as damage, verifiers check it like any other line.
    """
    if not path.exists():
        return []
    data = path.read_bytes()
    lines = data.split(b"\n")
    if lines and lines[-1] == b"":
        lines.pop()
    return lines


def append_line(path: Path, value: Any) -> bytes:
    """Append ``canonical(value)`` and a newline, fsync, and return the bytes written."""
    line = canonical(value) + b"\n"
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        written = 0
        while written < len(line):
            written += os.write(fd, line[written:])
        os.fsync(fd)
    finally:
        os.close(fd)
    return line


def write_once(path: Path, data: bytes) -> None:
    """Create ``path`` with mode 0600; fail if it exists."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
