"""Identifier and timestamp helpers for recorder objects.

Identifiers are a short prefix and a ULID (48-bit millisecond time and 80 random bits in
Crockford base32), matching the patterns in docs/contracts/common.schema.json.
Timestamps are RFC 3339 UTC with millisecond precision and a ``Z`` suffix.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime
from typing import Final

__all__ = ["format_ts", "new_id", "parse_ts"]

_ALPHABET: Final = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_PREFIXES: Final = frozenset({"chn", "rec", "bdl"})


def new_id(prefix: str, now: datetime | None = None) -> str:
    """Return ``<prefix>_<ULID>`` for one of the recorder's id prefixes."""
    if prefix not in _PREFIXES:
        raise ValueError(f"unknown id prefix: {prefix}")
    moment = now if now is not None else datetime.now(UTC)
    millis = int(moment.timestamp() * 1000) & ((1 << 48) - 1)
    value = (millis << 80) | secrets.randbits(80)
    chars = []
    for _ in range(26):
        chars.append(_ALPHABET[value & 31])
        value >>= 5
    return f"{prefix}_{''.join(reversed(chars))}"


def format_ts(moment: datetime) -> str:
    """Format an aware datetime as ``YYYY-MM-DDTHH:MM:SS.mmmZ`` in UTC."""
    if moment.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware")
    utc = moment.astimezone(UTC)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"


def parse_ts(text: str) -> datetime:
    """Parse a timestamp written by :func:`format_ts` (milliseconds optional)."""
    if not text.endswith("Z"):
        raise ValueError("timestamp must end with Z")
    return datetime.fromisoformat(text[:-1] + "+00:00").astimezone(UTC)
