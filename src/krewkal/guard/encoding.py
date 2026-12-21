"""Encoded-content detector: base64, hex, escape sequences, binary and high-entropy runs.

Written from the encoding definitions (RFC 4648 for base64, base64url and
base16) and Shannon's entropy measure. Two families:

- ``encoded_text``: a run that decodes to readable text. Readable text has no
  reason to be encoded in a post, and an encoded instruction is the classic way
  to slip past word filters. The decoded text is returned so the caller can
  scan it with the pattern families.
- ``opaque_blob``: a long run with mixed letter case, digits and high
  character entropy that does not decode to text (a key, a compressed or
  encrypted payload). Identifiers with a known shape (KrewKal ids, hex hashes)
  are skipped.

The detector reads the ``plain`` view (hidden characters removed), so runs
split by zero-width characters are seen whole.
"""

from __future__ import annotations

import base64
import binascii
import math
import re
from collections import Counter
from dataclasses import dataclass

MIN_B64_RUN = 16
MIN_BLOB_RUN = 32
BLOB_ENTROPY_BITS = 4.3
MIN_DECODED_CHARS = 8

_B64_RUN = re.compile(r"(?<![A-Za-z0-9+/_\-=])[A-Za-z0-9+/_\-]{16,}={0,2}(?![A-Za-z0-9+/_\-=])")
_HEX_RUN = re.compile(r"(?<![0-9A-Fa-f])(?:[0-9A-Fa-f]{2}){8,}(?![0-9A-Fa-f])")
_HEX_ESCAPES = re.compile(r"(?:\\x[0-9A-Fa-f]{2}){6,}")
_UNICODE_ESCAPES = re.compile(r"(?:\\u[0-9A-Fa-f]{4}){6,}")
_PERCENT_RUN = re.compile(r"(?:%[0-9A-Fa-f]{2}){6,}")
_BINARY_RUN = re.compile(r"(?<![01])(?:[01]{8}[ ]?){6,}(?![01])")
_ID_SHAPE = re.compile(r"^[a-z]{2,8}_[0-9A-HJKMNP-TV-Z]{26}$")


@dataclass(frozen=True, slots=True)
class EncodingHit:
    """One encoded run. ``decoded`` holds the readable text for ``encoded_text`` hits."""

    family: str
    rule: str
    start: int
    end: int
    decoded: str = ""


def shannon_entropy(s: str) -> float:
    """Shannon entropy of the character distribution of ``s``, in bits per character."""
    if not s:
        return 0.0
    n = len(s)
    return -sum((c / n) * math.log2(c / n) for c in Counter(s).values())


def readable(data: bytes) -> str | None:
    """Return ``data`` as text if it is UTF-8 and reads like text, else None."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if len(text) < MIN_DECODED_CHARS:
        return None
    printable = sum(1 for c in text if c.isprintable() or c in "\n\t\r")
    letters = sum(1 for c in text if c.isalpha())
    if printable / len(text) < 0.95 or letters / len(text) < 0.5:
        return None
    if " " not in text and letters / len(text) < 0.8:
        return None
    return text


def _b64_decode(token: str) -> bytes | None:
    body = token.rstrip("=")
    urlsafe = "-" in body or "_" in body
    if urlsafe and ("+" in body or "/" in body):
        return None
    for trim in (0, 1, 2, 3):
        cand = body[: len(body) - trim] if trim else body
        if len(cand) % 4 == 1:
            continue
        padded = cand + "=" * (-len(cand) % 4)
        try:
            if urlsafe:
                return base64.urlsafe_b64decode(padded)
            return base64.b64decode(padded, validate=True)
        except (binascii.Error, ValueError):
            continue
    return None


def _is_blob(token: str) -> bool:
    core = token.rstrip("=")
    if len(core) < MIN_BLOB_RUN or _ID_SHAPE.match(core):
        return False
    has_upper = any(c.isupper() for c in core)
    has_lower = any(c.islower() for c in core)
    has_digit = any(c.isdigit() for c in core)
    if not (has_upper and has_lower and has_digit):
        return False
    return shannon_entropy(core) >= BLOB_ENTROPY_BITS


def _decode_hex_like(rule: str, token: str) -> bytes | None:
    try:
        if rule == "hex_run":
            return bytes.fromhex(token)
        if rule in ("hex_escapes", "percent_run"):
            return bytes.fromhex(re.sub(r"\\x|%", "", token))
        if rule == "unicode_escapes":
            text = "".join(chr(int(h, 16)) for h in re.findall(r"[0-9A-Fa-f]{4}", token))
            return text.encode("utf-8", "surrogatepass")
        if rule == "binary_run":
            bits = token.replace(" ", "")
            return bytes(int(bits[i : i + 8], 2) for i in range(0, len(bits) - 7, 8))
    except ValueError:
        return None
    return None


def check_encoding(text: str, skip: list[tuple[int, int]] | None = None) -> list[EncodingHit]:
    """Find encoded runs in ``text`` (the plain view).

    ``skip`` lists spans already explained by another check (for example a
    secret the scanner will redact); runs inside them are ignored.
    """
    skip = skip or []

    def skipped(a: int, b: int) -> bool:
        return any(a < e and s < b for s, e in skip)

    hits: list[EncodingHit] = []
    for m in _B64_RUN.finditer(text):
        token = m.group(0)
        if skipped(m.start(), m.end()):
            continue
        raw = _b64_decode(token)
        decoded = readable(raw) if raw is not None else None
        if decoded is not None:
            hits.append(EncodingHit("encoded_text", "base64_text", m.start(), m.end(), decoded))
        elif _is_blob(token):
            hits.append(EncodingHit("opaque_blob", "high_entropy_run", m.start(), m.end()))
    for rule, pattern in (
        ("hex_run", _HEX_RUN),
        ("hex_escapes", _HEX_ESCAPES),
        ("unicode_escapes", _UNICODE_ESCAPES),
        ("percent_run", _PERCENT_RUN),
        ("binary_run", _BINARY_RUN),
    ):
        for m in pattern.finditer(text):
            if skipped(m.start(), m.end()):
                continue
            raw = _decode_hex_like(rule, m.group(0))
            decoded = readable(raw) if raw is not None else None
            if decoded is not None:
                hits.append(EncodingHit("encoded_text", rule, m.start(), m.end(), decoded))
    return hits
