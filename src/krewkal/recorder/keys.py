"""Ed25519 signing keys, key entries and key stores for the recorder.

Implements docs/contracts/recorder.md section 4.1:

- ``key_id`` is ``ed25519:`` and the first 16 hex characters of SHA-256 over the raw
  32-byte public key.
- ``keys.jsonl`` line 1 is self-signed; every later entry is signed by the key it replaces.
- A verifier trusts a key only through an unbroken signature path from the first key.

Private keys live in a :class:`KeyStore`: the macOS keychain (through ``/usr/bin/security``),
the Linux Secret Service (through ``secret-tool``), or a 0600 file fallback that callers
must warn about. Secrets never travel on a command line: they go through stdin.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Protocol

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

from krewkal.recorder.canonical import KEY_PREFIX, b64url_decode, b64url_encode, canonical
from krewkal.recorder.validate import key_entry_errors

__all__ = [
    "DEFAULT_SERVICE",
    "FileKeyStore",
    "KeyStore",
    "KeyStoreError",
    "MacKeychainStore",
    "SecretServiceStore",
    "SigningKey",
    "TrustedKey",
    "default_keystore",
    "key_id_for",
    "make_key_entry",
    "resolve_key_path",
    "signature_ok",
]

DEFAULT_SERVICE: Final = "krewkal"
_SECURITY: Final = "/usr/bin/security"
_NOT_FOUND_MAC: Final = 44


class KeyStoreError(RuntimeError):
    """A key store could not be read or written."""


def key_id_for(public_raw: bytes) -> str:
    """Return the key id for a raw 32-byte Ed25519 public key."""
    if len(public_raw) != 32:
        raise ValueError("an Ed25519 public key is 32 bytes")
    return "ed25519:" + hashlib.sha256(public_raw).hexdigest()[:16]


class SigningKey:
    """An Ed25519 private key with its public key and key id."""

    def __init__(self, private: Ed25519PrivateKey) -> None:
        self._private = private
        self.public_raw: bytes = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.key_id: str = key_id_for(self.public_raw)

    @classmethod
    def generate(cls) -> SigningKey:
        """Create a new random key."""
        return cls(Ed25519PrivateKey.generate())

    @classmethod
    def from_seed(cls, seed: bytes) -> SigningKey:
        """Load a key from its 32-byte seed (the RFC 8032 private key)."""
        return cls(Ed25519PrivateKey.from_private_bytes(seed))

    def seed(self) -> bytes:
        """Return the 32-byte seed. Only key stores should call this."""
        return self._private.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())

    @property
    def public_b64(self) -> str:
        """The public key as base64url without padding."""
        return b64url_encode(self.public_raw)

    def sign(self, data: bytes) -> str:
        """Sign ``data`` and return the signature as base64url without padding."""
        return b64url_encode(self._private.sign(data))


def signature_ok(public_raw: bytes, data: bytes, sig: str) -> bool:
    """Return True if ``sig`` (base64url) is a valid Ed25519 signature of ``data``."""
    try:
        raw = b64url_decode(sig)
        Ed25519PublicKey.from_public_bytes(public_raw).verify(raw, data)
    except (ValueError, InvalidSignature):
        return False
    return True


def _key_signing_input(entry: dict[str, Any]) -> bytes:
    return KEY_PREFIX + canonical({k: v for k, v in entry.items() if k != "sig"})


def make_key_entry(
    chain_id: str,
    new_key: SigningKey,
    signer: SigningKey,
    created_at: str,
    replaces: str | None = None,
) -> dict[str, Any]:
    """Build and sign one ``keys.jsonl`` entry.

    The first entry has ``signer is new_key`` and no ``replaces``. A rotation entry has
    ``replaces`` set to the old key id and is signed by the old key.
    """
    if (replaces is None) != (signer.key_id == new_key.key_id):
        raise ValueError("the first key signs itself; a rotation is signed by the old key")
    if replaces is not None and replaces != signer.key_id:
        raise ValueError("a rotation entry is signed by the key it replaces")
    entry: dict[str, Any] = {
        "schema": "krewkal.key/1",
        "chain_id": chain_id,
        "key_id": new_key.key_id,
        "public_key": new_key.public_b64,
        "created_at": created_at,
        "signed_by": signer.key_id,
    }
    if replaces is not None:
        entry["replaces"] = replaces
    entry["sig"] = signer.sign(_key_signing_input(entry))
    return entry


@dataclass(frozen=True)
class TrustedKey:
    """A key on the trusted path, in order from the first key."""

    key_id: str
    public_raw: bytes
    index: int


def resolve_key_path(
    entries: list[dict[str, Any]], chain_id: str
) -> tuple[list[TrustedKey], list[str]]:
    """Walk ``keys.jsonl`` entries and return the trusted key path and any errors.

    The path stops at the first entry that does not verify; the errors explain why.
    """
    path: list[TrustedKey] = []
    errors: list[str] = []
    for index, entry in enumerate(entries):
        where = f"keys.jsonl line {index + 1}"
        problems = key_entry_errors(entry)
        if problems:
            errors.append(f"{where}: {'; '.join(problems)}")
            break
        if entry["chain_id"] != chain_id:
            errors.append(f"{where}: chain_id does not match")
            break
        public_raw = b64url_decode(entry["public_key"])
        if len(public_raw) != 32 or key_id_for(public_raw) != entry["key_id"]:
            errors.append(f"{where}: key_id does not match public_key")
            break
        if index == 0:
            if entry["signed_by"] != entry["key_id"] or "replaces" in entry:
                errors.append(f"{where}: the first key must be self-signed")
                break
            signer_raw = public_raw
        else:
            previous = path[-1]
            if entry.get("replaces") != previous.key_id or entry["signed_by"] != previous.key_id:
                errors.append(f"{where}: must replace and be signed by {previous.key_id}")
                break
            if any(k.key_id == entry["key_id"] for k in path):
                errors.append(f"{where}: key {entry['key_id']} appears twice")
                break
            signer_raw = previous.public_raw
        if not signature_ok(signer_raw, _key_signing_input(entry), entry["sig"]):
            errors.append(f"{where}: signature does not verify")
            break
        path.append(TrustedKey(entry["key_id"], public_raw, index))
    return path, errors


class KeyStore(Protocol):
    """Where private signing keys are kept. Secrets are raw bytes."""

    fallback: bool
    """True for stores that are plain files; the daemon warns on every start."""

    def get(self, account: str) -> bytes | None:
        """Return the secret for ``account``, or None if there is none."""

    def put(self, account: str, secret: bytes) -> None:
        """Store or replace the secret for ``account``."""

    def delete(self, account: str) -> None:
        """Remove the secret for ``account`` if present."""


class FileKeyStore:
    """File fallback: one 0600 file per account in a 0700 directory. Not a keychain."""

    fallback = True

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def _path(self, account: str) -> Path:
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in account)
        return self.directory / f"{safe}.secret"

    def get(self, account: str) -> bytes | None:
        """Read the secret file, if any."""
        path = self._path(account)
        if not path.exists():
            return None
        return bytes.fromhex(path.read_text(encoding="ascii").strip())

    def put(self, account: str, secret: bytes) -> None:
        """Write the secret file with mode 0600."""
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.directory, 0o700)
        path = self._path(account)
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            handle.write(secret.hex())
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)

    def delete(self, account: str) -> None:
        """Remove the secret file."""
        self._path(account).unlink(missing_ok=True)


def _run(argv: list[str], stdin: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    # Fixed argv from this module; no shell. Secrets are passed on stdin only.
    try:
        return subprocess.run(argv, input=stdin, capture_output=True, check=False, timeout=15)  # noqa: S603
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise KeyStoreError(f"{Path(argv[0]).name} did not complete: {type(exc).__name__}") from exc


class MacKeychainStore:
    """macOS keychain through ``/usr/bin/security``.

    ``keychain`` selects a keychain file; None uses the user's default keychain. Tests pass
    a temporary keychain so they never touch the login keychain.
    """

    fallback = False

    def __init__(self, service: str = DEFAULT_SERVICE, keychain: Path | None = None) -> None:
        for value in (service, str(keychain or "")):
            if any(c.isspace() or c in "\"'\\" for c in value):
                raise ValueError("service and keychain path must not contain spaces or quotes")
        self.service = service
        self.keychain = keychain

    def _tail(self) -> list[str]:
        return [str(self.keychain)] if self.keychain is not None else []

    def get(self, account: str) -> bytes | None:
        """Look the item up; None if it does not exist."""
        argv = [_SECURITY, "find-generic-password", "-s", self.service, "-a", account, "-w"]
        result = _run(argv + self._tail())
        if result.returncode == _NOT_FOUND_MAC:
            return None
        if result.returncode != 0:
            raise KeyStoreError(f"keychain read failed: {result.stderr.decode(errors='replace')}")
        return bytes.fromhex(result.stdout.decode("ascii").strip())

    def put(self, account: str, secret: bytes) -> None:
        """Add or update the item. The secret goes through ``security -i`` on stdin."""
        if any(c.isspace() or c in "\"'\\" for c in account):
            raise ValueError("account must not contain spaces or quotes")
        if self.keychain is not None and not self.keychain.exists():
            raise KeyStoreError(f"keychain {self.keychain} does not exist")
        words = ["add-generic-password", "-U", "-s", self.service, "-a", account]
        words += ["-l", f"{self.service}-recorder", "-w", secret.hex(), *self._tail()]
        line = " ".join(words)
        result = _run([_SECURITY, "-i"], stdin=(line + "\n").encode("ascii"))
        if result.returncode != 0 or result.stderr.strip():
            raise KeyStoreError(f"keychain write failed: {result.stderr.decode(errors='replace')}")
        if self.get(account) != secret:
            raise KeyStoreError("keychain write could not be read back")

    def delete(self, account: str) -> None:
        """Delete the item if present."""
        argv = [_SECURITY, "delete-generic-password", "-s", self.service, "-a", account]
        result = _run(argv + self._tail())
        if result.returncode not in (0, _NOT_FOUND_MAC):
            raise KeyStoreError(f"keychain delete failed: {result.stderr.decode(errors='replace')}")


class SecretServiceStore:
    """Linux Secret Service through ``secret-tool`` (libsecret)."""

    fallback = False

    def __init__(self, service: str = DEFAULT_SERVICE, tool: str | None = None) -> None:
        found = tool or shutil.which("secret-tool")
        if found is None:
            raise KeyStoreError("secret-tool is not installed")
        self.tool = found
        self.service = service

    def get(self, account: str) -> bytes | None:
        """Look the item up; None if it does not exist."""
        argv = [self.tool, "lookup", "service", self.service, "account", account]
        result = _run(argv)
        text = result.stdout.decode("ascii", errors="replace").strip()
        if result.returncode != 0 or not text:
            return None
        return bytes.fromhex(text)

    def put(self, account: str, secret: bytes) -> None:
        """Store the item; the secret goes on stdin."""
        label = f"--label={self.service} recorder signing key"
        argv = [self.tool, "store", label, "service", self.service, "account", account]
        result = _run(argv, stdin=secret.hex().encode("ascii"))
        if result.returncode != 0:
            raise KeyStoreError(f"secret-tool store failed: {result.stderr.decode()}")

    def delete(self, account: str) -> None:
        """Clear the item."""
        _run([self.tool, "clear", "service", self.service, "account", account])


def default_keystore(home: Path, service: str = DEFAULT_SERVICE) -> KeyStore:
    """Pick the platform keychain, or the file fallback under ``$KREWKAL_HOME/secrets``."""
    if sys.platform == "darwin" and Path(_SECURITY).exists():
        return MacKeychainStore(service)
    if sys.platform.startswith("linux") and shutil.which("secret-tool"):
        return SecretServiceStore(service)
    return FileKeyStore(home / "secrets")
