"""Encryption of content fields at rest, and the blind search index.

Design (ADR 0006):

- One 32-byte **data key** per KrewKal home, kept in the OS keychain.
- Two subkeys are derived from it with HKDF-SHA256: a field key for AES-256-GCM and an
  index key for the blind search index. The data key itself is never used directly.
- Each encrypted field is ``version (1 byte) || key id (8 bytes) || nonce (12 bytes) ||
  ciphertext || tag (16 bytes)``. The associated data binds the ciphertext to its table,
  column and row, so a field copied into another row or column fails to decrypt.
- The **key id** is the first 8 bytes of SHA-256 over ``krewkal.datakey/1\\n`` and the key.
  It lets the store tell "wrong key" apart from "damaged field" before decrypting.
- **Blind index.** Search terms are lowercased words; each is stored in the FTS5 index as
  a keyed hash (HMAC-SHA256 with the index key, 20 hex characters). The index holds no
  plaintext. It still reveals which rows share a term and how often terms repeat, which
  ADR 0006 accepts. Stemming and prefix search are not available.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from krewkal.core.errors import WrongKeyError

FIELD_VERSION = 1
KEY_BYTES = 32
NONCE_BYTES = 12
KEY_ID_BYTES = 8
HEADER_BYTES = 1 + KEY_ID_BYTES + NONCE_BYTES
MAX_TERMS = 4096

_WORD = re.compile(r"[0-9a-z]+(?:['_][0-9a-z]+)*")


def new_data_key() -> bytes:
    """32 random bytes from the OS."""
    return os.urandom(KEY_BYTES)


def data_key_id(key: bytes) -> bytes:
    """8-byte id of a data key."""
    return hashlib.sha256(b"krewkal.datakey/1\n" + key).digest()[:KEY_ID_BYTES]


def _derive(key: bytes, info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=KEY_BYTES, salt=None, info=info).derive(key)


def field_aad(table: str, column: str, row_id: str) -> bytes:
    """Associated data that binds a ciphertext to one table, column and row."""
    return f"krewkal.field/1\n{table}\n{column}\n{row_id}".encode()


def terms(text: str, limit: int = MAX_TERMS) -> list[str]:
    """Distinct lowercase words of ``text`` in first-seen order, at most ``limit``."""
    seen: dict[str, None] = {}
    for word in _WORD.findall(text.lower()):
        if len(word) < 2 and not word.isdigit():
            continue
        seen.setdefault(word, None)
        if len(seen) >= limit:
            break
    return list(seen)


class FieldCipher:
    """AES-256-GCM for content fields, plus keyed hashes for the blind index."""

    def __init__(self, data_key: bytes) -> None:
        if len(data_key) != KEY_BYTES:
            raise ValueError("data key must be 32 bytes")
        self.key_id = data_key_id(data_key)
        self._aead = AESGCM(_derive(data_key, b"krewkal.field-key/1"))
        self._index_key = _derive(data_key, b"krewkal.blind-index/1")

    def encrypt(self, plaintext: bytes, aad: bytes) -> bytes:
        """Encrypt one field."""
        nonce = os.urandom(NONCE_BYTES)
        sealed = self._aead.encrypt(nonce, plaintext, aad)
        return bytes([FIELD_VERSION]) + self.key_id + nonce + sealed

    def decrypt(self, blob: bytes, aad: bytes) -> bytes:
        """Decrypt one field. Raises :class:`WrongKeyError` on any mismatch."""
        if len(blob) < HEADER_BYTES + 16 or blob[0] != FIELD_VERSION:
            raise WrongKeyError("encrypted field is damaged or has an unknown version")
        if blob[1 : 1 + KEY_ID_BYTES] != self.key_id:
            raise WrongKeyError("encrypted field was written with a different data key")
        nonce = blob[1 + KEY_ID_BYTES : HEADER_BYTES]
        try:
            return self._aead.decrypt(nonce, blob[HEADER_BYTES:], aad)
        except InvalidTag as exc:
            raise WrongKeyError("encrypted field failed authentication") from exc

    def blind_term(self, term: str) -> str:
        """Keyed hash of one search term, as it is stored in the FTS5 index."""
        digest = hmac.new(self._index_key, term.encode("utf-8"), hashlib.sha256).hexdigest()
        return "t" + digest[:20]

    def blind_text(self, text: str) -> str:
        """The index document for ``text``: its blinded terms separated by spaces."""
        return " ".join(self.blind_term(t) for t in terms(text))

    def blind_query(self, query: str, max_terms: int = 16, op: str = "OR") -> str:
        """A safe FTS5 expression over the blinded terms of ``query`` (empty if none)."""
        if op not in {"OR", "AND"}:
            raise ValueError("op must be OR or AND")
        words = terms(query, max_terms)
        return f" {op} ".join(f'"{self.blind_term(w)}"' for w in words)
