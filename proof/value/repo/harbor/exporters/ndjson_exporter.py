"""Newline-delimited JSON export."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator

from harbor.exporters.schema import FIELDS


def export(rows: Iterable[dict]) -> Iterator[str]:
    for row in rows:
        yield json.dumps({f: row.get(f) for f in FIELDS}) + "\n"
