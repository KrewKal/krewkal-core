"""Hashes and signing inputs of recorder objects (docs/contracts/recorder.md sections 3 and 4).

Each function excludes the field that carries the result (``hash`` or ``sig``) and adds the
domain prefix line for its object type.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from krewkal.recorder.canonical import (
    CHECKPOINT_PREFIX,
    CONTENT_PREFIX,
    RECORD_PREFIX,
    canonical,
    domain_hash,
    sha256_bytes,
)

__all__ = ["checkpoint_hash", "checkpoint_signing_input", "content_hash", "record_hash"]


def record_hash(record: Mapping[str, Any]) -> str:
    """Hash of a record; the ``hash`` field is excluded."""
    return domain_hash(RECORD_PREFIX, {k: v for k, v in record.items() if k != "hash"})


def checkpoint_signing_input(checkpoint: Mapping[str, Any]) -> bytes:
    """Bytes an Ed25519 checkpoint signature covers; the ``sig`` field is excluded."""
    return CHECKPOINT_PREFIX + canonical({k: v for k, v in checkpoint.items() if k != "sig"})


def checkpoint_hash(checkpoint: Mapping[str, Any]) -> str:
    """SHA-256 of a checkpoint's signing input; the next checkpoint's ``prev_checkpoint``."""
    return sha256_bytes(checkpoint_signing_input(checkpoint))


def content_hash(content: Any) -> str:
    """``content_sha256`` of a post or lesson content object (``krewkal.content/1``).

    For posts the content object is ``{subject, body, attachments}`` (post.md). The caller
    passes the same object it stored; the bundle carries it under ``content``.
    """
    return domain_hash(CONTENT_PREFIX, content)
