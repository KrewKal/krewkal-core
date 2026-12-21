"""Judge credentials: OS keychain references only (docs/contracts/judge.md section 2).

A profile names its key as ``keychain:<service>/<account>``. The key is read from the OS
keychain at call time and never written to config files, records, logs or error messages.
Environment variables are never read for keys (judge.md section 3).
"""

from __future__ import annotations

import re
from typing import Protocol

import keyring
import keyring.errors

from krewkal.judge.verdict import JudgeError

KEY_REF = re.compile(r"^keychain:([a-z0-9._-]{1,64})/([a-z0-9._-]{1,64})$")
#: KrewKal's own keychain service (store key, device key, recorder signing key). A judge
#: profile may never name it: reading would send KrewKal's secrets to a judge endpoint as an
#: API key, and ``judge set-key`` would overwrite them.
RESERVED_SERVICES = frozenset({"dev.krewkal"})


class KeyStore(Protocol):
    """Reads and writes judge keys by service and account."""

    def get(self, service: str, account: str) -> str | None:
        """The key, or None."""
        ...

    def set(self, service: str, account: str, secret: str) -> None:
        """Store or replace the key."""
        ...


class OsKeyStore:
    """The OS keychain through ``keyring``."""

    def get(self, service: str, account: str) -> str | None:
        """The key, or None when there is none or no keychain works."""
        try:
            return keyring.get_password(service, account)
        except keyring.errors.KeyringError:
            return None

    def set(self, service: str, account: str, secret: str) -> None:
        """Store the key. Raises :class:`JudgeError` when no keychain works."""
        try:
            keyring.set_password(service, account, secret)
        except keyring.errors.KeyringError as exc:
            raise JudgeError("no_keychain", "the OS keychain is not available") from exc


class MemoryKeyStore:
    """An in-process key store for tests."""

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], str] = {}

    def get(self, service: str, account: str) -> str | None:
        """The key, or None."""
        return self.items.get((service, account))

    def set(self, service: str, account: str, secret: str) -> None:
        """Store the key."""
        self.items[(service, account)] = secret


def parse_key_ref(ref: str) -> tuple[str, str]:
    """``keychain:<service>/<account>`` to ``(service, account)``."""
    match = KEY_REF.match(ref)
    if not match:
        raise JudgeError("no_key", "the key reference is not keychain:<service>/<account>")
    if match.group(1) in RESERVED_SERVICES:
        raise JudgeError("no_key", "the key reference names KrewKal's own keychain service")
    return match.group(1), match.group(2)


def read_key(store: KeyStore, ref: str) -> str:
    """The key a profile references. The error never contains the key."""
    service, account = parse_key_ref(ref)
    secret = store.get(service, account)
    if not secret:
        raise JudgeError("no_key", "no key in the keychain for this profile")
    return secret
