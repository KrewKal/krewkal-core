"""Governed-workspace markers the hook shim reads without the daemon (ADR 0031a).

Stdlib only, so the shim can import it. The approved copy of each workspace policy lives
in the daemon's encrypted store, which the shim cannot read. So that the shim can tell,
on its own, whether a hook call comes from a governed workspace, the daemon also keeps one
empty-content marker file per workspace with an applied policy:

    $KREWKAL_HOME/governed/<hex SHA-256 of the workspace root path>

The name is the same path hash as ``root_sha256`` in the store, without the ``sha256:``
prefix. The daemon writes the marker before it stores a newly applied policy, and on
every start it writes a marker for every policy already in the store. Markers are never
removed by the daemon: a stale marker only keeps a folder fail-closed.

The directory sits inside ``$KREWKAL_HOME``, which self-protection guards against agent
reads and writes, so an agent cannot delete a marker to turn a workspace "ungoverned".

:func:`lookup` walks up from a working directory and answers ``governed``,
``ungoverned`` or ``unknown``. ``unknown`` means the home has a store but no marker
directory yet (a home from before markers existed whose daemon has not started since);
the shim treats it as governed.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import tempfile
from collections.abc import Iterable
from typing import Literal

DIR_NAME = "governed"
STORE_REL = os.path.join("store", "krewkal.db")
MAX_DEPTH = 64
PREFIX = "sha256:"

State = Literal["governed", "ungoverned", "unknown"]


def marker_dir(home: str) -> str:
    """``$KREWKAL_HOME/governed``."""
    return os.path.join(home, DIR_NAME)


def marker_name(root_sha256: str) -> str:
    """The file name for a ``sha256:<hex>`` root hash: the hex part only."""
    hexpart = root_sha256.removeprefix(PREFIX)
    if len(hexpart) != 64 or any(c not in "0123456789abcdef" for c in hexpart):
        raise ValueError(f"not a root hash: {root_sha256!r}")
    return hexpart


def path_hash(path: str) -> str:
    """Hex SHA-256 of a path's bytes (same as ``krewkal.core.runs.root_sha256``)."""
    return hashlib.sha256(os.fsencode(path)).hexdigest()


def _ensure_dir(path: str) -> None:
    os.makedirs(path, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)


def _write(directory: str, name: str, root_sha256: str) -> None:
    target = os.path.join(directory, name)
    if os.path.isfile(target):
        return
    fd, tmp = tempfile.mkstemp(prefix=f".{name[:8]}.", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as fh:
            fh.write(root_sha256 + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def write_marker(home: str, root_sha256: str) -> None:
    """Mark one workspace as governed. Raises ``OSError`` or ``ValueError``."""
    directory = marker_dir(home)
    _ensure_dir(directory)
    _write(directory, marker_name(root_sha256), root_sha256)


def sync(home: str, root_hashes: Iterable[str]) -> int:
    """Write a marker for every applied policy; return how many were missing.

    On a home without the directory, the markers are written into a temporary directory
    that is renamed into place only when complete, so the shim never sees a partial set
    as the final answer (it sees ``unknown`` until the rename).
    """
    hashes = list(root_hashes)
    directory = marker_dir(home)
    if os.path.isdir(directory):
        missing = 0
        for value in hashes:
            name = marker_name(value)
            if not os.path.isfile(os.path.join(directory, name)):
                _write(directory, name, value)
                missing += 1
        return missing
    staging = tempfile.mkdtemp(prefix=f".{DIR_NAME}.", dir=home)
    try:
        for value in hashes:
            _write(staging, marker_name(value), value)
        os.chmod(staging, 0o700)
        os.replace(staging, directory)
    except BaseException:
        for entry in os.listdir(staging) if os.path.isdir(staging) else []:
            with contextlib.suppress(OSError):
                os.unlink(os.path.join(staging, entry))
        with contextlib.suppress(OSError):
            os.rmdir(staging)
        raise
    return len(hashes)


def lookup(home: str, cwd: str) -> tuple[State, str | None]:
    """Whether ``cwd`` is in a governed workspace, and the governed root when it is.

    Reads only ``stat`` results: no cache, nothing written. Walks up from the real path
    of ``cwd`` to ``/`` (at most :data:`MAX_DEPTH` levels), as the daemon does when it
    looks for the applied policy.
    """
    directory = marker_dir(home)
    if not os.path.isdir(directory):
        if os.path.exists(os.path.join(home, STORE_REL)):
            return "unknown", None
        return "ungoverned", None
    path = os.path.realpath(cwd)
    for _ in range(MAX_DEPTH):
        if os.path.exists(os.path.join(directory, path_hash(path))):
            return "governed", path
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return "ungoverned", None
