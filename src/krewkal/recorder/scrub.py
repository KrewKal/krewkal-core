"""Scrub presets for incident bundles (docs/contracts/recorder.md section 6).

``strict`` leaves posts and lessons out and hashes absolute paths. ``standard`` keeps
posts and lessons but replaces secrets, email addresses, home-directory paths and long
runs of base64-alphabet characters with ``[scrubbed:<type>]``. ``none`` keeps everything.

These patterns are written for this module. They err on the side of removing too much:
a scrubbed bundle is for sharing, and the content hash still proves what was stored.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from typing import Any, Final, Literal

__all__ = ["ScrubPreset", "scrub_run_object", "scrub_text", "scrub_value"]

ScrubPreset = Literal["none", "standard", "strict"]

_PATTERNS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    (
        "private_key",
        re.compile(
            r"-----BEGIN [A-Z ]{0,40}PRIVATE KEY-----.*?(-----END [A-Z ]{0,40}-----|$)", re.S
        ),
    ),
    ("secret", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("secret", re.compile(r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}")),
    ("secret", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}")),
    ("secret", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}")),
    ("secret", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{8,}")),
    (
        "secret",
        re.compile(
            r"(?i)\b(password|passwd|secret|token|api[_-]?key|access[_-]?key)"
            r"(\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|\S+)"
        ),
    ),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")),
    ("home_path", re.compile(r"(/Users/|/home/|/root/|~/)[^\s\"'<>|;,)]*")),
    ("token", re.compile(r"[A-Za-z0-9+/_=-]{21,}")),
)

_PRESENCE_KEYS: Final = frozenset({"os_user", "presence", "approved_by", "user", "username"})


def scrub_text(text: str) -> str:
    """Apply the ``standard`` text rules to one string."""
    for label, pattern in _PATTERNS:
        if label == "secret" and pattern.groups >= 3:
            text = pattern.sub(lambda m: f"{m.group(1)}{m.group(2)}[scrubbed:secret]", text)
        else:
            text = pattern.sub(f"[scrubbed:{label}]", text)
    return text


def scrub_value(value: Any) -> Any:
    """Apply :func:`scrub_text` to every string inside a JSON value, keys included."""
    if isinstance(value, str):
        return scrub_text(value)
    if isinstance(value, list):
        return [scrub_value(v) for v in value]
    if isinstance(value, dict):
        return {scrub_text(str(k)): scrub_value(v) for k, v in value.items()}
    return value


def _hash_path(path: str) -> str:
    return "[path:" + hashlib.sha256(path.encode("utf-8")).hexdigest()[:16] + "]"


def _paths_and_presence(value: Any) -> Any:
    if isinstance(value, str):
        return _hash_path(value) if value.startswith(("/", "~")) else value
    if isinstance(value, list):
        return [_paths_and_presence(v) for v in value]
    if isinstance(value, dict):
        return {
            k: _paths_and_presence(v)
            for k, v in value.items()
            if not any(part in _PRESENCE_KEYS for part in str(k).lower().split("."))
        }
    return value


def scrub_run_object(run: Mapping[str, Any], preset: ScrubPreset) -> Any:
    """Return ``run.json`` content for a preset.

    ``none`` keeps the object. ``standard`` and ``strict`` hash absolute paths (workspace
    paths are absolute; workspace-relative strings are kept) and drop presence details
    such as OS user names.
    """
    if preset == "none":
        return dict(run)
    return _paths_and_presence(dict(run))
