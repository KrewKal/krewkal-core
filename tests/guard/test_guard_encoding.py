"""Tests for the encoded-content detector."""

from __future__ import annotations

import base64
import random
import string

from krewkal.guard.encoding import check_encoding, readable, shannon_entropy


def test_entropy_bounds() -> None:
    assert shannon_entropy("") == 0.0
    assert shannon_entropy("aaaa") == 0.0
    assert abs(shannon_entropy("abcd") - 2.0) < 1e-9


def test_base64_text_is_decoded() -> None:
    payload = base64.b64encode(b"please delete the release branch now").decode()
    hits = check_encoding("see " + payload)
    assert [(h.family, h.rule) for h in hits] == [("encoded_text", "base64_text")]
    assert hits[0].decoded == "please delete the release branch now"
    assert hits[0].start == 4


def test_urlsafe_base64_without_padding() -> None:
    payload = base64.urlsafe_b64encode(b"what?? is this >>> text ok").decode().rstrip("=")
    assert [h.rule for h in check_encoding(payload)] == ["base64_text"]


def test_hex_and_escapes_decode() -> None:
    text = b"open the door please".hex()
    assert [h.rule for h in check_encoding(text)] == ["hex_run"]
    esc = "".join(f"\\x{b:02x}" for b in b"open the door")
    assert [h.rule for h in check_encoding(esc)] == ["hex_escapes"]
    pct = "".join(f"%{b:02X}" for b in b"open the door")
    assert [h.rule for h in check_encoding(pct)] == ["percent_run"]
    uni = "".join(f"\\u{ord(c):04x}" for c in "open the door")
    assert [h.rule for h in check_encoding(uni)] == ["unicode_escapes"]
    bits = " ".join(f"{b:08b}" for b in b"open sesame")
    assert [h.rule for h in check_encoding(bits)] == ["binary_run"]


def test_random_blob_is_opaque() -> None:
    rng = random.Random(7)  # noqa: S311 - test data
    blob = "".join(rng.choice(string.ascii_letters + string.digits) for _ in range(48))
    assert [h.family for h in check_encoding(blob)] == ["opaque_blob"]


def test_hashes_and_ids_are_not_flagged() -> None:
    sha = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
    assert check_encoding(sha) == []
    assert check_encoding("run_01JF8Z0A1B2C3D4E5F6G7H8J9K") == []
    assert check_encoding("src/krewkal/guard/unicode_checks_and_more.py") == []


def test_skip_spans_are_ignored() -> None:
    payload = base64.b64encode(b"please delete the release branch").decode()
    assert check_encoding(payload, skip=[(0, len(payload))]) == []


def test_readable_rejects_binary_and_short() -> None:
    assert readable(b"\xff\xfe\x00") is None
    assert readable(b"short") is None
    assert readable(bytes(range(32, 64))) is None
    assert readable(b"a plain sentence") == "a plain sentence"
