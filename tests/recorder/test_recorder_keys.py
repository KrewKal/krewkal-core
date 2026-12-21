"""Signing keys, key entries, key stores and validators against the contract schema.

The macOS keychain test uses a temporary keychain file with a KrewKal-specific service
name. It never touches the login keychain and the keychain search list stays unchanged.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from krewkal.recorder import FileKeyStore, MacKeychainStore, default_keystore
from krewkal.recorder.keys import (
    KeyStoreError,
    SigningKey,
    key_id_for,
    make_key_entry,
    resolve_key_path,
    signature_ok,
)
from krewkal.recorder.validate import (
    checkpoint_errors,
    key_entry_errors,
    manifest_errors,
    record_errors,
)

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / "docs" / "contracts"
CHAIN = "chn_01JF8YZZ0A1B2C3D4E5F6G7H8J"
TS = "2026-12-21T10:00:00.000Z"


def test_key_id_and_signatures() -> None:
    key = SigningKey.from_seed(bytes(32))
    assert key.key_id == key_id_for(key.public_raw)
    assert key.key_id.startswith("ed25519:")
    assert len(key.key_id) == 24
    sig = key.sign(b"data")
    assert len(sig) == 86
    assert signature_ok(key.public_raw, b"data", sig)
    assert not signature_ok(key.public_raw, b"other", sig)
    assert not signature_ok(key.public_raw, b"data", "!!")
    assert SigningKey.from_seed(key.seed()).key_id == key.key_id
    with pytest.raises(ValueError, match="32 bytes"):
        key_id_for(b"short")


def test_key_path_rules() -> None:
    first, second, third = (SigningKey.generate() for _ in range(3))
    e1 = make_key_entry(CHAIN, first, first, TS)
    e2 = make_key_entry(CHAIN, second, first, TS, replaces=first.key_id)
    e3 = make_key_entry(CHAIN, third, second, TS, replaces=second.key_id)
    path, errors = resolve_key_path([e1, e2, e3], CHAIN)
    assert errors == []
    assert [k.key_id for k in path] == [first.key_id, second.key_id, third.key_id]
    # A rotation signed by a key other than the one it replaces is cut off.
    rogue = make_key_entry(CHAIN, third, third, TS)
    path, errors = resolve_key_path([e1, rogue], CHAIN)
    assert len(path) == 1
    assert errors
    # Wrong chain, skipped link, and a non-self-signed first entry all fail.
    assert resolve_key_path([e1], "chn_01JF8YZZ0A1B2C3D4E5F6G7H8Z")[1]
    assert resolve_key_path([e1, e3], CHAIN)[1]
    assert resolve_key_path([e2], CHAIN)[1]
    with pytest.raises(ValueError, match="signed by"):
        make_key_entry(CHAIN, second, third, TS, replaces=first.key_id)
    with pytest.raises(ValueError, match="first key signs itself"):
        make_key_entry(CHAIN, second, first, TS)


def test_file_key_store(tmp_path: Path) -> None:
    store = FileKeyStore(tmp_path / "secrets")
    assert store.get("a") is None
    store.put("a", b"\x01\x02")
    assert store.get("a") == b"\x01\x02"
    assert (tmp_path / "secrets" / "a.secret").stat().st_mode & 0o777 == 0o600
    store.put("a", b"\x03")
    assert store.get("a") == b"\x03"
    store.delete("a")
    store.delete("a")
    assert store.get("a") is None


def test_default_keystore_never_returns_none(tmp_path: Path) -> None:
    store = default_keystore(tmp_path, service="krewkal-test-unused")
    assert hasattr(store, "fallback")


@pytest.fixture
def temp_keychain(tmp_path: Path) -> Iterator[Path]:
    if sys.platform != "darwin" or not Path("/usr/bin/security").exists():
        pytest.skip("macOS keychain only")
    path = tmp_path / "krewkal-test.keychain-db"
    before = subprocess.run(
        ["/usr/bin/security", "list-keychains", "-d", "user"],
        capture_output=True,
        check=True,
    ).stdout
    subprocess.run(
        ["/usr/bin/security", "create-keychain", "-p", "krewkal-test", str(path)], check=True
    )
    subprocess.run(
        ["/usr/bin/security", "unlock-keychain", "-p", "krewkal-test", str(path)], check=True
    )
    try:
        yield path
    finally:
        subprocess.run(["/usr/bin/security", "delete-keychain", str(path)], check=False)
        after = subprocess.run(
            ["/usr/bin/security", "list-keychains", "-d", "user"],
            capture_output=True,
            check=True,
        ).stdout
        assert after == before


def test_mac_keychain_store(temp_keychain: Path) -> None:
    store = MacKeychainStore("krewkal-test-recorder", keychain=temp_keychain)
    assert store.fallback is False
    assert store.get("acct") is None
    store.put("acct", bytes(range(32)))
    assert store.get("acct") == bytes(range(32))
    store.put("acct", b"\xff" * 32)
    assert store.get("acct") == b"\xff" * 32
    store.delete("acct")
    assert store.get("acct") is None
    with pytest.raises(ValueError, match="account"):
        store.put("bad account", b"x")
    with pytest.raises(ValueError, match="service"):
        MacKeychainStore("bad service")


def test_mac_keychain_reports_errors(tmp_path: Path) -> None:
    if sys.platform != "darwin":
        pytest.skip("macOS keychain only")
    store = MacKeychainStore("krewkal-test-recorder", keychain=tmp_path / "missing.keychain-db")
    with pytest.raises(KeyStoreError, match="does not exist"):
        store.put("acct", b"x")
    assert store.get("acct") is None


def _validator(definition: str | None) -> Draft202012Validator:
    schemas = [json.loads(p.read_text()) for p in CONTRACTS.glob("*.schema.json")]
    registry: Registry[Any] = Registry().with_resources(
        (s["$id"], Resource.from_contents(s, default_specification=DRAFT202012)) for s in schemas
    )
    target: dict[str, Any] = {"$ref": "https://krewkal.dev/schemas/record.schema.json"}
    if definition is not None:
        target = {"$ref": f"https://krewkal.dev/schemas/record.schema.json#/$defs/{definition}"}
    return Draft202012Validator(target, registry=registry)


_CHECKS = {
    None: record_errors,
    "checkpoint": checkpoint_errors,
    "key_entry": key_entry_errors,
    "bundle_manifest": manifest_errors,
}


@pytest.mark.parametrize(
    "path",
    sorted((CONTRACTS / "examples").glob("record*.json")),
    ids=lambda p: p.name,
)
def test_validators_agree_with_schema_on_examples(path: Path) -> None:
    stem = path.name.split(".")[0]
    definition = stem.split("--")[1] if "--" in stem else None
    value = json.loads(path.read_text())
    schema_ok = _validator(definition).is_valid(value)
    ours_ok = not _CHECKS[definition](value)
    assert schema_ok == ours_ok == (".valid." in path.name)


def test_generated_objects_match_schema(tmp_path: Path) -> None:
    from krewkal.recorder import Recorder
    from tests.recorder.recorder_helpers import Clock, write_run

    home = tmp_path / "kk"
    rec = Recorder.create(home, FileKeyStore(tmp_path / "s"), clock=Clock())
    write_run(rec)
    rec.rotate_key()
    rec.close()
    directory = home / "recorder"
    for name, definition in (
        ("records.jsonl", None),
        ("checkpoints.jsonl", "checkpoint"),
        ("keys.jsonl", "key_entry"),
    ):
        validator = _validator(definition)
        for line in (directory / name).read_text().splitlines():
            value = json.loads(line)
            assert validator.is_valid(value), (name, value)
            assert not _CHECKS[definition](value)
