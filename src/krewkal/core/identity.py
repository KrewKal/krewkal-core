"""Ed25519 keys held in the keychain: the device identity and the recorder signing key.

- The **device identity** names this KrewKal home. It replaces the earlier agent's 0600
  ``device.key`` file (spec section 3.11).
- The **recorder signing key** signs checkpoints and incident bundles
  (docs/contracts/recorder.md section 4.1). Core stores it; the recorder decides what to
  sign. :meth:`SigningKeys.rotate` is the rotation hook: core creates the new key, hands
  both keys to the recorder's callback (which writes the key entry signed by the old key,
  the ``key.rotated`` record and the rotation checkpoint), and only then makes the new key
  current. If the callback fails, the old key stays current and the new one is discarded.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from krewkal.core.keychain import Keychain

DEVICE_KEY = "device-identity"
SIGNING_KEY = "recorder-signing"
SIGNING_KEY_PENDING = "recorder-signing.pending"


def _raw_private(key: Ed25519PrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()
    )


def public_bytes(key: Ed25519PrivateKey) -> bytes:
    """The 32-byte raw public key."""
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def key_id(key: Ed25519PrivateKey) -> str:
    """``ed25519:`` and 16 hex characters of SHA-256 over the raw public key."""
    return "ed25519:" + hashlib.sha256(public_bytes(key)).hexdigest()[:16]


def _load(raw: bytes) -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(raw)


class DeviceIdentity:
    """The device's Ed25519 key, created on first use and kept in the keychain."""

    def __init__(self, keychain: Keychain) -> None:
        raw = keychain.get_or_create(DEVICE_KEY, lambda: _raw_private(Ed25519PrivateKey.generate()))
        self._key = _load(raw)

    @property
    def key_id(self) -> str:
        """Key id of the device key."""
        return key_id(self._key)

    @property
    def public_key(self) -> bytes:
        """Raw public key."""
        return public_bytes(self._key)

    def sign(self, message: bytes) -> bytes:
        """Ed25519 signature over ``message``."""
        return self._key.sign(message)


RotationHook = Callable[[Ed25519PrivateKey, Ed25519PrivateKey], None]


@dataclass(frozen=True)
class Rotation:
    """Result of a signing key rotation."""

    old_key_id: str
    new_key_id: str


class SigningKeys:
    """The recorder signing key in the keychain, with a rotation hook."""

    def __init__(self, keychain: Keychain) -> None:
        self._keychain = keychain

    def exists(self) -> bool:
        """True once a signing key has been created."""
        return self._keychain.get(SIGNING_KEY) is not None

    def create(self) -> Ed25519PrivateKey:
        """Create the first signing key. Refuses when one already exists."""
        if self.exists():
            raise RuntimeError("a signing key already exists; rotate it instead")
        raw = _raw_private(Ed25519PrivateKey.generate())
        self._keychain.set(SIGNING_KEY, raw)
        return _load(raw)

    def current(self) -> Ed25519PrivateKey | None:
        """The current signing key, or None before :meth:`create`."""
        raw = self._keychain.get(SIGNING_KEY)
        return None if raw is None else _load(raw)

    def pending(self) -> Ed25519PrivateKey | None:
        """A new key left by an interrupted rotation, for the recorder to reconcile."""
        raw = self._keychain.get(SIGNING_KEY_PENDING)
        return None if raw is None else _load(raw)

    def discard_pending(self) -> None:
        """Forget a pending key."""
        self._keychain.delete(SIGNING_KEY_PENDING)

    def rotate(self, hook: RotationHook) -> Rotation:
        """Create a new key, run ``hook(old, new)``, then make the new key current.

        The pending key is kept in the keychain while the hook runs, so a crash in between
        leaves both keys recoverable. On any exception from the hook, the pending key is
        discarded and the exception propagates; the old key stays current.
        """
        old = self.current()
        if old is None:
            raise RuntimeError("no signing key to rotate; create one first")
        raw_new = _raw_private(Ed25519PrivateKey.generate())
        self._keychain.set(SIGNING_KEY_PENDING, raw_new)
        new = _load(raw_new)
        try:
            hook(old, new)
        except BaseException:
            self.discard_pending()
            raise
        self._keychain.set(SIGNING_KEY, raw_new)
        self.discard_pending()
        return Rotation(old_key_id=key_id(old), new_key_id=key_id(new))
