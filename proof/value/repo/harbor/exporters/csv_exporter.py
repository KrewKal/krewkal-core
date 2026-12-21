"""CSV export."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Iterator

from harbor.exporters.schema import FIELDS


def _line(values: list[str]) -> str:
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerow(values)
    return buf.getvalue()


def export(rows: Iterable[dict]) -> Iterator[str]:
    yield _line(list(FIELDS))
    for row in rows:
        yield _line(["" if row.get(f) is None else str(row.get(f)) for f in FIELDS])
