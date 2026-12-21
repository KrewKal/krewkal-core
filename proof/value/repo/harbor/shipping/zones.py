"""The zone price table."""

from __future__ import annotations

import tomllib
from pathlib import Path

_TABLE = Path(__file__).with_name("zones.toml")


def load() -> dict[str, dict[str, int]]:
    return tomllib.loads(_TABLE.read_text())["zones"]
