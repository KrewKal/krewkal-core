"""The one clock for harbor code. Tests freeze it."""

from __future__ import annotations

from datetime import UTC, datetime

_frozen: datetime | None = None


def freeze(iso: str) -> None:
    global _frozen
    _frozen = parse(iso)


def unfreeze() -> None:
    global _frozen
    _frozen = None


def now() -> datetime:
    return _frozen if _frozen is not None else datetime.now(UTC)


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def iso_now() -> str:
    return iso(now())


def parse(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)
