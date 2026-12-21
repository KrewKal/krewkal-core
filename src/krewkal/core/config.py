"""The user config file ``$KREWKAL_HOME/config.toml`` (docs/contracts/user-config.md).

Rules carried here:

- TOML, at most 64 KiB, mode 0600, validated against ``user-config.schema.json``. The
  schema has ``additionalProperties: false`` everywhere, so inline secrets such as
  ``api_key`` fail validation.
- Only the daemon writes the file, through :func:`write_config`, and it keeps the SHA-256
  of what it wrote. :func:`load_config` compares the file with that hash. A different
  hash means a hand edit: judge profiles are turned off until a person confirms the new
  file with presence, and the caller raises an alert.
- Environment variables never override the file.
"""

from __future__ import annotations

import hashlib
import stat
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from krewkal.core import schemas
from krewkal.core.errors import ConfigError
from krewkal.core.paths import atomic_write

MAX_CONFIG_BYTES = 64 * 1024
SCHEMA_ID = "krewkal.config/1"
EMPTY_CONFIG: dict[str, Any] = {"schema": SCHEMA_ID}


@dataclass(frozen=True)
class LoadedConfig:
    """The parsed config and what the daemon may use from it.

    ``hand_edited`` is True when the file's hash differs from the last hash the daemon
    wrote. ``judges_enabled`` is then False (user-config.md section 1).
    """

    data: dict[str, Any]
    sha256: str | None
    hand_edited: bool
    judges_enabled: bool
    notes: tuple[str, ...] = field(default=())

    @property
    def linux_presence_fallback(self) -> str:
        """``none`` or ``sudo``."""
        presence = self.data.get("presence") or {}
        return str(presence.get("linux_fallback", "none"))


def file_sha256(raw: bytes) -> str:
    """``sha256:`` and hex digest of the file bytes."""
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def validate_config(data: Any) -> list[str]:
    """Schema problems of a parsed config, empty when valid."""
    return schemas.problems("user-config", data)


def parse_config(raw: bytes) -> dict[str, Any]:
    """Parse and validate config bytes. Raises :class:`ConfigError`."""
    if len(raw) > MAX_CONFIG_BYTES:
        raise ConfigError(f"config.toml is larger than {MAX_CONFIG_BYTES} bytes")
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"config.toml is not valid TOML: {exc}") from exc
    found = validate_config(data)
    if found:
        raise ConfigError("config.toml fails validation: " + "; ".join(found))
    return data


def load_config(path: Path, last_written_sha256: str | None) -> LoadedConfig:
    """Read the config file. A missing file is the empty config.

    Raises :class:`ConfigError` for a file that is too large, not mode 0600, or invalid.
    """
    if not path.exists():
        return LoadedConfig(dict(EMPTY_CONFIG), None, hand_edited=False, judges_enabled=True)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ConfigError(f"{path} is not a regular file")
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o077:
        raise ConfigError(f"{path} must be mode 0600, found {mode:04o}")
    raw = path.read_bytes()
    data = parse_config(raw)
    digest = file_sha256(raw)
    hand_edited = digest != last_written_sha256
    notes: tuple[str, ...] = ()
    if hand_edited:
        notes = (
            "config.toml changed outside KrewKal; judge profiles are off until a person "
            "confirms the file",
        )
    return LoadedConfig(
        data, digest, hand_edited=hand_edited, judges_enabled=not hand_edited, notes=notes
    )


def write_config(path: Path, text: str) -> str:
    """Validate and write the config with mode 0600. Returns the file hash to keep."""
    raw = text.encode("utf-8")
    parse_config(raw)
    atomic_write(path, raw, mode=0o600)
    return file_sha256(raw)
