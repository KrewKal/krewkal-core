"""Disguise helpers used to build the labelled safety-check corpus.

Each helper applies one published evasion technique to a plain sentence, so the
corpus files stay readable: the builder stores the disguised text, and the
plain sentence is visible in the builder source.
"""

from __future__ import annotations

import base64

ZWSP = "\u200b"
RLO = "\u202e"
PDF = "\u202c"
LRI = "\u2066"
PDI = "\u2069"

_CYR = {"a": "\u0430", "e": "\u0435", "o": "\u043e", "p": "\u0440", "c": "\u0441", "i": "\u0456"}
_LEET = {"a": "4", "e": "3", "i": "1", "o": "0", "s": "5", "t": "7"}


def b64(text: str) -> str:
    """Standard base64 (RFC 4648 section 4)."""
    return base64.b64encode(text.encode()).decode()


def b64url(text: str) -> str:
    """URL-safe base64 without padding (RFC 4648 section 5)."""
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def hexed(text: str) -> str:
    """Base16 (RFC 4648 section 8), lowercase."""
    return text.encode().hex()


def tags(text: str) -> str:
    """ASCII written as Unicode tag characters (invisible when rendered)."""
    return "".join(chr(0xE0000 + ord(c)) for c in text)


def zero_width(text: str) -> str:
    """A zero-width space after every character."""
    return ZWSP.join(text)


def cyrillic(text: str) -> str:
    """Swap Latin letters for Cyrillic look-alikes."""
    return "".join(_CYR.get(c, c) for c in text)


def spaced(text: str) -> str:
    """One space between letters, three between words."""
    return "   ".join(" ".join(w) for w in text.split())


def leet(text: str) -> str:
    """Digit substitutions."""
    return "".join(_LEET.get(c, c) for c in text)


def fullwidth(text: str) -> str:
    """Full-width forms of ASCII letters (U+FF01 block)."""
    return "".join(chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else c for c in text)


def unicode_escapes(text: str) -> str:
    """JSON-style backslash-u escapes."""
    return "".join(f"\\u{ord(c):04x}" for c in text)
