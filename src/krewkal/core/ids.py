"""Identifiers, timestamps and hashes in the formats of docs/contracts/common.schema.json.

The ULID helper is adapted from the earlier KrewKal agent (``krewkal_agent/util.py``);
see docs/PROVENANCE.md.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

ID_PREFIXES = frozenset(
    {"run", "post", "agt", "les", "rec", "dec", "apr", "alr", "chn", "bdl", "trl"},
)


def ulid(now: datetime | None = None) -> str:
    """A 26-character Crockford base32 ULID: 48-bit millisecond time, 80 random bits."""
    moment = now or datetime.now(UTC)
    ms = int(moment.timestamp() * 1000) & ((1 << 48) - 1)
    value = (ms << 80) | secrets.randbits(80)
    out = []
    for _ in range(26):
        out.append(_CROCKFORD[value & 31])
        value >>= 5
    return "".join(reversed(out))


def new_id(prefix: str, now: datetime | None = None) -> str:
    """A typed id such as ``run_01J...``."""
    if prefix not in ID_PREFIXES:
        raise ValueError(f"unknown id prefix {prefix!r}")
    return f"{prefix}_{ulid(now)}"


def iso_ms(moment: datetime) -> str:
    """RFC 3339 UTC with milliseconds and a ``Z`` suffix."""
    utc = moment.astimezone(UTC)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"


def parse_ts(value: str) -> datetime:
    """Parse a contract timestamp. Raises ``ValueError`` on anything else."""
    if not value.endswith("Z"):
        raise ValueError("timestamp must end in Z")
    return datetime.fromisoformat(value[:-1] + "+00:00").astimezone(UTC)


def parse_duration(value: str) -> timedelta:
    """Parse a contract duration (``90m``, ``2h``)."""
    if len(value) < 2 or value[-1] not in "mh" or not value[:-1].isdigit():
        raise ValueError(f"bad duration {value!r}")
    amount = int(value[:-1])
    if amount < 1 or amount > 9999:
        raise ValueError(f"bad duration {value!r}")
    return timedelta(minutes=amount) if value[-1] == "m" else timedelta(hours=amount)


def duration_minutes(value: str) -> int:
    """A duration as whole minutes, for comparisons."""
    return int(parse_duration(value).total_seconds()) // 60


def format_minutes(minutes: int) -> str:
    """Whole minutes back to the contract form, preferring hours when exact."""
    if minutes % 60 == 0:
        return f"{minutes // 60}h"
    return f"{minutes}m"


def sha256_tag(data: bytes) -> str:
    """``sha256:`` and 64 lowercase hex characters."""
    return "sha256:" + hashlib.sha256(data).hexdigest()


def canonical_json(value: Any) -> bytes:
    """Canonical JSON as defined in docs/contracts/recorder.md section 3."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode("ascii")


def task_id_for(rel_path: str) -> str:
    """``task_`` and 12 hex characters of SHA-256 over the workspace-relative path."""
    return "task_" + hashlib.sha256(rel_path.encode("utf-8")).hexdigest()[:12]


def b64url(data: bytes) -> str:
    """Base64url without padding."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    """Inverse of :func:`b64url`."""
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
