"""Property-based tests: any change to a fully signed chain is caught by verify.

Hypothesis builds chains of random length and content, then applies one random
mutation: a byte flip, a deleted line, two swapped lines or a truncation, in any of the
records, checkpoints or keys files. Verify must never report ``pass`` afterwards.
"""

from __future__ import annotations

import tempfile
from collections.abc import Sequence
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from jsonschema import Draft202012Validator

from krewkal.recorder import FileKeyStore, Recorder, RecorderPaths, RecordRejectedError
from krewkal.recorder.validate import attr_errors
from krewkal.recorder.verify import ChainData, verify_chain
from tests.recorder.recorder_helpers import AGENT, RUN_A, Clock

_ATTR_VALUE = st.one_of(
    st.integers(min_value=-(2**53) + 1, max_value=2**53 - 1),
    st.booleans(),
    st.none(),
    st.text(alphabet=st.characters(min_codepoint=32, max_codepoint=126), max_size=40),
)
_EVENTS = st.lists(
    st.tuples(st.sampled_from(["decision", "alert", "heartbeat", "post.created"]), _ATTR_VALUE),
    min_size=1,
    max_size=25,
)
_FILES = ("records", "checkpoints", "keys")


def _build(events: Sequence[tuple[str, object]], rotate_at: int | None) -> ChainData:
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp) / "kk"
        rec = Recorder.create(home, FileKeyStore(Path(tmp) / "secrets"), clock=Clock())
        for index, (kind, value) in enumerate(events):
            if rotate_at == index:
                rec.rotate_key()
            actor = AGENT if kind != "heartbeat" else {"kind": "daemon"}
            rec.append(kind, actor=actor, attrs={"krewkal.sample": value}, run_id=RUN_A)
            if index % 7 == 3:
                rec.checkpoint("state_change")
        rec.close()
        paths = RecorderPaths(home)
        return ChainData(
            chain_id=rec.chain_id,
            records=paths.records.read_bytes().splitlines(),
            checkpoints=paths.checkpoints.read_bytes().splitlines(),
            keys=paths.keys.read_bytes().splitlines(),
        )


@st.composite
def _chains(draw: st.DrawFn) -> ChainData:
    events = draw(_EVENTS)
    rotate_at = draw(st.one_of(st.none(), st.integers(min_value=0, max_value=len(events) - 1)))
    return _build(events, rotate_at)


def _copy(data: ChainData) -> ChainData:
    return ChainData(data.chain_id, list(data.records), list(data.checkpoints), list(data.keys))


_SETTINGS = settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])


@_SETTINGS
@given(_chains())
def test_unchanged_chain_passes(data: ChainData) -> None:
    report = verify_chain(data)
    assert report.status == "pass", report.to_json()


@_SETTINGS
@given(_chains(), st.sampled_from(_FILES), st.data())
def test_byte_flip_is_caught(data: ChainData, which: str, draw: st.DataObject) -> None:
    lines: list[bytes] = getattr(data, which)
    index = draw.draw(st.integers(min_value=0, max_value=len(lines) - 1))
    line = lines[index]
    pos = draw.draw(st.integers(min_value=0, max_value=len(line) - 1))
    new = draw.draw(st.integers(min_value=0, max_value=255).filter(lambda b: b != line[pos]))
    mutated = _copy(data)
    getattr(mutated, which)[index] = line[:pos] + bytes([new]) + line[pos + 1 :]
    assert verify_chain(mutated).status == "fail"


@_SETTINGS
@given(_chains(), st.sampled_from(_FILES), st.data())
def test_deleted_line_is_caught(data: ChainData, which: str, draw: st.DataObject) -> None:
    lines: list[bytes] = getattr(data, which)
    index = draw.draw(st.integers(min_value=0, max_value=len(lines) - 1))
    mutated = _copy(data)
    del getattr(mutated, which)[index]
    assert verify_chain(mutated).status != "pass"


@_SETTINGS
@given(_chains(), st.sampled_from(_FILES), st.data())
def test_swapped_lines_are_caught(data: ChainData, which: str, draw: st.DataObject) -> None:
    lines: list[bytes] = getattr(data, which)
    if len(lines) < 2:
        return
    i = draw.draw(st.integers(min_value=0, max_value=len(lines) - 2))
    j = draw.draw(st.integers(min_value=i + 1, max_value=len(lines) - 1))
    mutated = _copy(data)
    target = getattr(mutated, which)
    target[i], target[j] = target[j], target[i]
    assert verify_chain(mutated).status == "fail"


@_SETTINGS
@given(_chains(), st.data())
def test_truncation_is_caught(data: ChainData, draw: st.DataObject) -> None:
    cut = draw.draw(st.integers(min_value=1, max_value=len(data.records)))
    mutated = _copy(data)
    mutated.records = mutated.records[: len(mutated.records) - cut]
    assert verify_chain(mutated).status != "pass"


_SCHEMA_ATTRS = st.dictionaries(
    st.text(alphabet="abcdefghijklmnopqrstuvwxyz._0123456789", min_size=1, max_size=30).map(
        lambda s: "krewkal." + s
    ),
    st.one_of(
        _ATTR_VALUE,
        st.floats(allow_nan=False),
        st.text(max_size=300),
        st.lists(st.one_of(st.integers(), st.text(max_size=140)), max_size=34),
    ),
    max_size=6,
)


@settings(max_examples=300, deadline=None)
@given(_SCHEMA_ATTRS)
def test_attr_validator_is_at_least_as_strict_as_schema(attrs: dict[str, object]) -> None:
    import json

    schema = json.loads(
        (Path(__file__).resolve().parents[2] / "docs/contracts/record.schema.json").read_text()
    )
    attrs_schema = schema["properties"]["attrs"]
    schema_ok = Draft202012Validator(attrs_schema).is_valid(attrs)
    ours_ok = not attr_errors(attrs)
    if ours_ok:
        assert schema_ok, attrs


def test_rejected_record_leaves_chain_valid(tmp_path: Path) -> None:
    rec = Recorder.create(tmp_path / "kk", FileKeyStore(tmp_path / "s"), clock=Clock())
    with pytest.raises(RecordRejectedError):
        rec.append("alert", attrs={"krewkal.text": "x"})
    rec.close()
    paths = RecorderPaths(tmp_path / "kk")
    data = ChainData(
        rec.chain_id,
        paths.records.read_bytes().splitlines(),
        paths.checkpoints.read_bytes().splitlines(),
        paths.keys.read_bytes().splitlines(),
    )
    assert verify_chain(data).status == "pass"
