"""Canonical JSON, domain-separated hashes and base64url helpers.

Implements docs/contracts/recorder.md section 3. Every hash the recorder computes is
``"sha256:" + hex(SHA-256(prefix + canonical(value)))`` where ``prefix`` is one of the
domain lines below. Canonical JSON is byte-identical to RFC 8785 (JCS) output for values
without floats or integers beyond 2**53 - 1 whose strings are ASCII. Records, checkpoints,
key entries and manifests are held to that (see validate.py). Content objects may hold
non-ASCII text; their hash uses the same ASCII-escaped form.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from typing import Any, Final

__all__ = [
    "BUNDLE_PREFIX",
    "CHECKPOINT_PREFIX",
    "CONTENT_PREFIX",
    "KEY_PREFIX",
    "MAX_SAFE_INT",
    "RECORD_PREFIX",
    "ZERO_HASH",
    "b64url_decode",
    "b64url_encode",
    "canonical",
    "domain_hash",
    "sha256_bytes",
]

RECORD_PREFIX: Final = b"krewkal.record/1\n"
CHECKPOINT_PREFIX: Final = b"krewkal.checkpoint/1\n"
KEY_PREFIX: Final = b"krewkal.key/1\n"
BUNDLE_PREFIX: Final = b"krewkal.bundle/1\n"
CONTENT_PREFIX: Final = b"krewkal.content/1\n"

ZERO_HASH: Final = "sha256:" + "0" * 64


MAX_SAFE_INT: Final = 2**53 - 1


def _reject_floats(value: Any) -> None:
    """Refuse floats and integers outside the range an IEEE double holds exactly.

    JCS serializes numbers as doubles, so only such integers give identical bytes.
    """
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, float):
            raise ValueError("floats are not allowed in canonical JSON")
        if isinstance(item, int) and not isinstance(item, bool) and abs(item) > MAX_SAFE_INT:
            raise ValueError("integers beyond 2**53 - 1 are not allowed in canonical JSON")
        if isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, list | tuple):
            stack.extend(item)


def canonical(value: Any) -> bytes:
    """Return the canonical JSON bytes of ``value`` (recorder.md section 3).

    Raises ValueError for floats, NaN or values JSON cannot represent.
    """
    _reject_floats(value)
    text = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )
    return text.encode("ascii")


def sha256_bytes(data: bytes) -> str:
    """Return ``sha256:<hex>`` of raw bytes."""
    return "sha256:" + hashlib.sha256(data).hexdigest()


def domain_hash(prefix: bytes, value: Any) -> str:
    """Return ``sha256:<hex>`` of ``prefix + canonical(value)``."""
    return sha256_bytes(prefix + canonical(value))


def b64url_encode(data: bytes) -> str:
    """Base64url without padding."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    """Decode base64url without padding. Raises ValueError on bad input."""
    if not text.isascii() or "=" in text:
        raise ValueError("base64url text must be ASCII without padding")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError) as exc:
        raise ValueError("bad base64url text") from exc
