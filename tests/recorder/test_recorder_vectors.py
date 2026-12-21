"""Canonical JSON and hash vectors, checked against an independent RFC 8785 serializer.

The serializer below follows RFC 8785 directly: object members sorted by UTF-16 code
units, strings escaped with the short escapes and lowercase ``\\u00xx`` for other control
characters, integers in their shortest form. It does not share code with
``krewkal.recorder.canonical``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from krewkal.recorder.canonical import b64url_decode, b64url_encode, canonical, domain_hash
from krewkal.recorder.ids import format_ts, new_id, parse_ts

ROOT = Path(__file__).resolve().parents[2]
VECTORS = json.loads((ROOT / "tests/vectors/recorder/vectors.json").read_text())
_SHORT = {'"': '\\"', "\\": "\\\\", "\b": "\\b", "\f": "\\f", "\n": "\\n", "\r": "\\r", "\t": "\\t"}


def _jcs_string(text: str) -> str:
    out = ['"']
    for char in text:
        if char in _SHORT:
            out.append(_SHORT[char])
        elif ord(char) < 0x20:
            out.append(f"\\u{ord(char):04x}")
        else:
            out.append(char)
    out.append('"')
    return "".join(out)


def jcs(value: Any) -> bytes:
    """RFC 8785 serialization of JSON values without floats."""

    def walk(item: Any) -> str:  # noqa: PLR0911
        if item is None:
            return "null"
        if item is True:
            return "true"
        if item is False:
            return "false"
        if isinstance(item, int):
            return str(item)
        if isinstance(item, str):
            return _jcs_string(item)
        if isinstance(item, list):
            return "[" + ",".join(walk(v) for v in item) + "]"
        if isinstance(item, dict):
            keys = sorted(item, key=lambda k: k.encode("utf-16-be"))
            return "{" + ",".join(f"{_jcs_string(k)}:{walk(item[k])}" for k in keys) + "}"
        raise TypeError(type(item))

    return walk(value).encode("utf-8")


@pytest.mark.parametrize("vector", VECTORS, ids=[f"{v['name']}-{i}" for i, v in enumerate(VECTORS)])
def test_vectors(vector: dict[str, Any]) -> None:
    prefix = vector["prefix"].encode() + b"\n"
    assert canonical(vector["value"]).decode() == vector["canonical"]
    assert jcs(vector["value"]).decode() == vector["canonical"]
    independent = "sha256:" + hashlib.sha256(prefix + jcs(vector["value"])).hexdigest()
    assert domain_hash(prefix, vector["value"]) == vector["expected"] == independent


def test_contract_example_hash() -> None:
    record = json.loads((ROOT / "docs/contracts/examples/record.valid.chain-0.json").read_text())
    body = {k: v for k, v in record.items() if k != "hash"}
    assert domain_hash(b"krewkal.record/1\n", body) == record["hash"]


_ASCII_JSON = st.recursive(
    st.one_of(
        st.none(),
        st.booleans(),
        st.integers(min_value=-(2**53) + 1, max_value=2**53 - 1),
        st.text(alphabet=st.characters(min_codepoint=32, max_codepoint=126), max_size=20),
    ),
    lambda children: st.one_of(
        st.lists(children, max_size=4),
        st.dictionaries(
            st.text(alphabet=st.characters(min_codepoint=32, max_codepoint=126), max_size=8),
            children,
        ),
    ),
    max_leaves=20,
)


@given(_ASCII_JSON)
def test_canonical_equals_jcs_for_printable_ascii(value: Any) -> None:
    assert canonical(value) == jcs(value)


def test_canonical_refuses_floats_and_big_ints() -> None:
    for bad in (1.5, [0.0], {"a": float("nan")}, 2**53, -(2**53)):
        with pytest.raises(ValueError, match="not allowed"):
            canonical(bad)
    assert canonical(2**53 - 1) == b"9007199254740991"


def test_base64url_round_trip() -> None:
    for raw in (b"", b"\x00", b"\xff" * 33, bytes(range(64))):
        text = b64url_encode(raw)
        assert "=" not in text
        assert b64url_decode(text) == raw
    for bad in ("abc=", "\u00e9", "a"):
        with pytest.raises(ValueError, match="base64url"):
            b64url_decode(bad)


def test_ids_and_timestamps() -> None:
    from datetime import UTC, datetime

    moment = datetime(2026, 12, 21, 10, 15, 2, 120999, tzinfo=UTC)
    assert format_ts(moment) == "2026-12-21T10:15:02.120Z"
    assert parse_ts("2026-12-21T10:15:02.120Z") == moment.replace(microsecond=120000)
    assert parse_ts("2026-12-21T10:15:02Z").second == 2
    ident = new_id("rec", moment)
    assert ident.startswith("rec_")
    assert len(ident) == 30
    assert new_id("rec", moment)[:14] == ident[:14]  # same millisecond prefix
    with pytest.raises(ValueError, match="prefix"):
        new_id("zzz")
    with pytest.raises(ValueError, match="aware"):
        format_ts(datetime(2026, 1, 1))
    with pytest.raises(ValueError, match="Z"):
        parse_ts("2026-12-21T10:15:02+00:00")
