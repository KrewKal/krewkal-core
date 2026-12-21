"""Access to secrets: the OS keychain first, a 0600 file only when explicitly opted in to.

Secrets (the store data key, the device identity key, the recorder signing key) live in the
OS keychain through the ``keyring`` package: macOS Keychain, or the Secret Service on
Linux. Each secret is one item under the service name ``dev.krewkal`` with an account name
that includes a short hash of the KrewKal home, so two homes on one machine (for example a
test home) never share keys.

When no keychain backend is usable the daemon refuses to start unless the person passed
``--insecure-file-keys``. With that opt-in, secrets are written to
``$KREWKAL_HOME/keys/`` with mode 0600 and a loud warning is printed on every start
(spec section 3.11, ADR 0006). A file key is readable by any process running as the same
user, and by backups.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

import keyring
import keyring.errors

from krewkal.core.errors import KeychainUnavailableError
from krewkal.core.ids import b64url, b64url_decode
from krewkal.core.paths import (
    KrewkalHome,
    atomic_write,
    check_private,
    check_secret_file,
    ensure_private_dir,
)

DEFAULT_SERVICE = "dev.krewkal"

FILE_FALLBACK_WARNING = (
    "WARNING: KrewKal keys are stored in files under {keys_dir} because no OS keychain is "
    "available and file keys were allowed with --insecure-file-keys. Any process running "
    "as this user, and any backup of this directory, can read them. The store's encryption "
    "at rest gives no protection against that. Install a keychain (macOS Keychain, or a "
    "Secret Service such as GNOME Keyring) and restart without that flag."
)

_ACCOUNT = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")


class SecretBackend(Protocol):
    """Where secret bytes are kept. ``kind`` is ``os`` or ``file``."""

    kind: str

    def get(self, account: str) -> bytes | None:
        """The secret for ``account``, or None when there is none."""
        ...

    def set(self, account: str, secret: bytes) -> None:
        """Store or replace the secret for ``account``."""
        ...

    def delete(self, account: str) -> None:
        """Remove the secret for ``account``. Missing is not an error."""
        ...


class OsKeyringBackend:
    """The OS keychain through ``keyring``. Values are stored as base64url text."""

    kind = "os"

    def __init__(self, service: str = DEFAULT_SERVICE) -> None:
        self.service = service

    @staticmethod
    def available() -> bool:
        """True when ``keyring`` found a real backend (not the fail or null backend)."""
        try:
            backend = keyring.get_keyring()
            return float(backend.priority) > 0
        except Exception:
            return False

    def get(self, account: str) -> bytes | None:
        """The secret for ``account``, or None."""
        value = keyring.get_password(self.service, account)
        return None if value is None else b64url_decode(value)

    def set(self, account: str, secret: bytes) -> None:
        """Store or replace the secret."""
        keyring.set_password(self.service, account, b64url(secret))

    def delete(self, account: str) -> None:
        """Remove the secret if present."""
        try:
            keyring.delete_password(self.service, account)
        except keyring.errors.PasswordDeleteError:
            return


class FileSecretBackend:
    """Secrets as 0600 files in a 0700 directory. Only used after an explicit opt-in."""

    kind = "file"

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        ensure_private_dir(directory)
        check_private(directory)

    def _path(self, account: str) -> Path:
        return self.directory / account

    def get(self, account: str) -> bytes | None:
        """The secret for ``account``, or None."""
        path = self._path(account)
        if not path.exists():
            return None
        check_secret_file(path)
        return b64url_decode(path.read_text("ascii").strip())

    def set(self, account: str, secret: bytes) -> None:
        """Store or replace the secret."""
        atomic_write(self._path(account), b64url(secret) + "\n", mode=0o600)

    def delete(self, account: str) -> None:
        """Remove the secret if present."""
        self._path(account).unlink(missing_ok=True)


def home_tag(home: KrewkalHome) -> str:
    """12 hex characters identifying one KrewKal home in account names."""
    real = home.root.resolve()
    return hashlib.sha256(str(real).encode("utf-8")).hexdigest()[:12]


class Keychain:
    """Secrets for one KrewKal home, namespaced by :func:`home_tag`."""

    def __init__(self, backend: SecretBackend, namespace: str) -> None:
        self.backend = backend
        self.namespace = namespace

    @property
    def kind(self) -> str:
        """``os`` or ``file``."""
        return self.backend.kind

    def _account(self, name: str) -> str:
        if not _ACCOUNT.match(name):
            raise ValueError(f"bad key name {name!r}")
        return f"{self.namespace}.{name}"

    def get(self, name: str) -> bytes | None:
        """The secret called ``name``, or None."""
        return self.backend.get(self._account(name))

    def set(self, name: str, secret: bytes) -> None:
        """Store or replace the secret called ``name``."""
        self.backend.set(self._account(name), secret)

    def delete(self, name: str) -> None:
        """Remove the secret called ``name``."""
        self.backend.delete(self._account(name))

    def get_or_create(self, name: str, factory: Callable[[], bytes]) -> bytes:
        """The secret called ``name``, created with ``factory`` when missing."""
        existing = self.get(name)
        if existing is not None:
            return existing
        secret = factory()
        self.set(name, secret)
        stored = self.get(name)
        if stored != secret:
            raise KeychainUnavailableError(f"the keychain did not keep the secret {name!r}")
        return secret


def open_keychain(
    home: KrewkalHome,
    *,
    allow_file_fallback: bool = False,
    service: str = DEFAULT_SERVICE,
    backend: SecretBackend | None = None,
    warn: Callable[[str], None] | None = None,
) -> Keychain:
    """The keychain for ``home``.

    Uses ``backend`` when given, otherwise the OS keychain. With no OS keychain, raises
    :class:`KeychainUnavailableError` unless ``allow_file_fallback`` is set, in which case
    it warns through ``warn`` and uses files under ``$KREWKAL_HOME/keys``.
    """
    namespace = home_tag(home)
    if backend is not None:
        return Keychain(backend, namespace)
    if OsKeyringBackend.available():
        return Keychain(OsKeyringBackend(service), namespace)
    if not allow_file_fallback:
        raise KeychainUnavailableError(
            "no OS keychain is available. Install one (macOS Keychain, or a Secret Service "
            "such as GNOME Keyring), or start the daemon with --insecure-file-keys to keep "
            "keys in files that any process running as you can read."
        )
    if warn is not None:
        warn(FILE_FALLBACK_WARNING.format(keys_dir=home.keys_dir))
    return Keychain(FileSecretBackend(home.keys_dir), namespace)
