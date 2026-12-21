"""Keychain access, the opt-in file fallback, the device identity and the recorder
signing-key rotation hook."""

from __future__ import annotations

import os
import stat
import uuid

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from krewkal.core.errors import KeychainUnavailableError, UnsafeHomeError
from krewkal.core.identity import DeviceIdentity, SigningKeys, key_id
from krewkal.core.keychain import (
    FileSecretBackend,
    Keychain,
    OsKeyringBackend,
    home_tag,
    open_keychain,
)
from krewkal.core.paths import KrewkalHome
from tests.core.core_helpers import MemorySecrets

TEST_SERVICE = "dev.krewkal.test"


def test_no_keychain_and_no_opt_in_refuses(home: KrewkalHome) -> None:
    assert not OsKeyringBackend.available()  # null backend from conftest
    with pytest.raises(KeychainUnavailableError, match="insecure-file-keys"):
        open_keychain(home)


def test_file_fallback_needs_opt_in_and_warns(home: KrewkalHome) -> None:
    warnings: list[str] = []
    chain = open_keychain(home, allow_file_fallback=True, warn=warnings.append)
    assert chain.kind == "file"
    assert len(warnings) == 1
    assert "WARNING" in warnings[0]
    assert "--insecure-file-keys" in warnings[0]
    chain.set("store-data-key", b"\x01" * 32)
    files = list(home.keys_dir.iterdir())
    assert len(files) == 1
    assert stat.S_IMODE(files[0].stat().st_mode) == 0o600
    assert stat.S_IMODE(home.keys_dir.stat().st_mode) == 0o700
    assert chain.get("store-data-key") == b"\x01" * 32
    chain.delete("store-data-key")
    assert chain.get("store-data-key") is None


def test_file_fallback_refuses_loose_key_file(home: KrewkalHome) -> None:
    backend = FileSecretBackend(home.keys_dir)
    backend.set("a", b"secret")
    os.chmod(home.keys_dir / "a", 0o644)
    with pytest.raises(UnsafeHomeError):
        backend.get("a")


def test_accounts_are_namespaced_per_home(home: KrewkalHome, tmp_path: os.PathLike[str]) -> None:
    other = KrewkalHome.resolve(os.path.join(tmp_path, "other"))
    assert home_tag(home) != home_tag(other)
    backend = MemorySecrets()
    Keychain(backend, home_tag(home)).set("k", b"1")
    assert Keychain(backend, home_tag(other)).get("k") is None
    with pytest.raises(ValueError, match="bad key name"):
        Keychain(backend, "x").get("../escape")


def test_get_or_create_is_stable(keychain: Keychain) -> None:
    first = keychain.get_or_create("k", lambda: b"one")
    assert keychain.get_or_create("k", lambda: b"two") == first == b"one"


def test_device_identity_persists_and_signs(keychain: Keychain) -> None:
    device = DeviceIdentity(keychain)
    again = DeviceIdentity(keychain)
    assert device.key_id == again.key_id
    assert device.key_id.startswith("ed25519:")
    sig = device.sign(b"hello")
    Ed25519PublicKey.from_public_bytes(again.public_key).verify(sig, b"hello")


def test_signing_key_rotation_hook(keychain: Keychain) -> None:
    keys = SigningKeys(keychain)
    assert keys.current() is None
    with pytest.raises(RuntimeError, match="create one first"):
        keys.rotate(lambda old, new: None)
    first = keys.create()
    with pytest.raises(RuntimeError, match="already exists"):
        keys.create()
    seen: list[tuple[str, str, bool]] = []

    def hook(old: Ed25519PrivateKey, new: Ed25519PrivateKey) -> None:
        pending = keys.pending()
        seen.append((key_id(old), key_id(new), pending is not None))
        # The recorder signs the new key entry with the old key.
        old.public_key().verify(old.sign(b"entry"), b"entry")

    result = keys.rotate(hook)
    current = keys.current()
    assert current is not None
    assert seen == [(key_id(first), key_id(current), True)]
    assert (result.old_key_id, result.new_key_id) == (key_id(first), key_id(current))
    assert keys.pending() is None


def test_failed_rotation_keeps_the_old_key(keychain: Keychain) -> None:
    keys = SigningKeys(keychain)
    first = keys.create()

    def hook(old: Ed25519PrivateKey, new: Ed25519PrivateKey) -> None:
        raise OSError("recorder could not write the key entry")

    with pytest.raises(OSError, match="key entry"):
        keys.rotate(hook)
    current = keys.current()
    assert current is not None
    assert key_id(current) == key_id(first)
    assert keys.pending() is None
    with pytest.raises(InvalidSignature):
        current.public_key().verify(b"\x00" * 64, b"x")


@pytest.mark.skipif(
    os.environ.get("KREWKAL_TEST_OS_KEYCHAIN") != "1",
    reason="set KREWKAL_TEST_OS_KEYCHAIN=1 to test the real OS keychain",
)
def test_os_keychain_round_trip(monkeypatch: pytest.MonkeyPatch, home: KrewkalHome) -> None:
    """Uses a KrewKal test service name and removes its item afterwards."""
    monkeypatch.delenv("PYTHON_KEYRING_BACKEND", raising=False)
    import keyring.core

    keyring.core.init_backend()
    if not OsKeyringBackend.available():
        pytest.skip("no OS keychain backend")
    backend = OsKeyringBackend(TEST_SERVICE)
    account = f"test-{uuid.uuid4().hex[:12]}"
    try:
        backend.set(account, b"\x00\x01secret")
        assert backend.get(account) == b"\x00\x01secret"
    finally:
        backend.delete(account)
    assert backend.get(account) is None
