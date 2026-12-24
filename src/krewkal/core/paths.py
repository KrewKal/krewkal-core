"""The ``$KREWKAL_HOME`` layout and the file-permission rules around it.

Layout (every directory 0700, every file 0600)::

    $KREWKAL_HOME/              default ~/.krewkal, KREWKAL_HOME overrides it
      config.toml               user config (docs/contracts/user-config.md)
      KILL                      global kill switch (docs/contracts/run.md section 4)
      run/                      daemon sockets (ADR 0006, threat model X5)
        krewkald.sock           decision socket: hooks, MCP and SDK clients
        krewkald-admin.sock     admin socket: CLI and console
        krewkald.pid            pid file, locked while the daemon runs
      runs/<run_id>/KILL        per-run kill switch
      runs/<run_id>/workspace   the run's workspace root, so the shim can match the
                                per-run kill file to a hook's cwd without the daemon
      store/krewkal.db          encrypted SQLite store
      keys/                     file fallback for keys, only when opted in
      recorder/                 recorder files (docs/contracts/recorder.md)
      logs/

When ``$KREWKAL_HOME/run/krewkald-admin.sock`` would be longer than the ``AF_UNIX`` limit
(a long ``HOME``, for example in a container), only the two sockets move to a short
directory: ``$XDG_RUNTIME_DIR/krewkal/<tag>`` when that variable names a private directory
of this user, otherwise ``/tmp/krewkal-<uid>/<tag>``. ``<tag>`` is 12 hex characters of the
SHA-256 of the home path, so two homes never share sockets. Both levels are 0700 and are
refused when another user owns them (:func:`check_private`). The pid file and everything
else stay under the home. See ADR 0006, "Amendment: short socket directory".

The ``atomic_write`` helper is adapted from the earlier KrewKal agent
(``krewkal_agent/util.py``); see docs/PROVENANCE.md.
"""

from __future__ import annotations

import contextlib
import os
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path

from krewkal.core.errors import UnsafeHomeError

HOME_ENV = "KREWKAL_HOME"
DECISION_SOCKET_NAME = "krewkald.sock"
ADMIN_SOCKET_NAME = "krewkald-admin.sock"
KILL_FILE_NAME = "KILL"
WORKSPACE_DIR_NAME = ".krewkal"
#: macOS limits ``sun_path`` to 104 bytes, Linux to 108. Use the smaller one.
MAX_SOCKET_PATH = 103
RUNTIME_ENV = "XDG_RUNTIME_DIR"
SHORT_TMP_ROOT = "/tmp"  # noqa: S108 - a per-user 0700 directory, owner-checked
SOCKET_TAG_LEN = 12


def _private_runtime_dir(value: str | None) -> str | None:
    """``value`` when it is an absolute directory this user owns with mode 0700."""
    if not value or not os.path.isabs(value):
        return None
    try:
        info = os.lstat(value)
    except OSError:
        return None
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) & 0o077
    ):
        return None
    return value


def short_socket_base() -> str:
    """The parent of short socket directories: ``$XDG_RUNTIME_DIR/krewkal`` or
    ``/tmp/krewkal-<uid>``."""
    runtime = _private_runtime_dir(os.environ.get(RUNTIME_ENV))
    if runtime is not None:
        return os.path.join(runtime, "krewkal")
    return os.path.join(SHORT_TMP_ROOT, f"krewkal-{os.getuid()}")


def socket_dir_for(root: str) -> str:
    """The directory holding both sockets for the KrewKal home ``root``.

    ``root/run`` when the longer socket path fits ``MAX_SOCKET_PATH``, otherwise a short
    per-home directory under :func:`short_socket_base`. Standard library only: the hook
    shim calls this on its fast path.
    """
    default = os.path.join(root, "run")
    if len(os.fsencode(os.path.join(default, ADMIN_SOCKET_NAME))) <= MAX_SOCKET_PATH:
        return default
    import hashlib  # noqa: PLC0415 - only on the long-home path

    tag = hashlib.sha256(os.fsencode(root)).hexdigest()[:SOCKET_TAG_LEN]
    return os.path.join(short_socket_base(), tag)


def short_socket_parent(root: str) -> str | None:
    """The parent of the short socket directory for ``root``, or ``None`` when the sockets
    stay in ``root/run``. Self-protection guards this directory like the home."""
    sockets = socket_dir_for(root)
    if sockets == os.path.join(root, "run"):
        return None
    return os.path.dirname(sockets)


def default_home() -> Path:
    """``$KREWKAL_HOME`` if set, otherwise ``~/.krewkal``."""
    env = os.environ.get(HOME_ENV)
    if env:
        return Path(env).expanduser()
    return Path.home() / ".krewkal"


@dataclass(frozen=True)
class KrewkalHome:
    """Paths under one KrewKal home directory."""

    root: Path

    @classmethod
    def resolve(cls, explicit: str | os.PathLike[str] | None = None) -> KrewkalHome:
        """An explicit ``--home`` wins over the environment (run.md section 4)."""
        base = Path(explicit).expanduser() if explicit is not None else default_home()
        return cls(base.absolute())

    @property
    def config(self) -> Path:
        """User config file."""
        return self.root / "config.toml"

    @property
    def kill_file(self) -> Path:
        """Global kill switch."""
        return self.root / KILL_FILE_NAME

    @property
    def run_dir(self) -> Path:
        """Directory holding the sockets and pid file."""
        return self.root / "run"

    @property
    def socket_dir(self) -> Path:
        """Directory holding the two sockets: ``run_dir``, or a short directory when the
        home path is too long for ``AF_UNIX`` (see :func:`socket_dir_for`)."""
        return Path(socket_dir_for(str(self.root)))

    @property
    def short_sockets(self) -> bool:
        """True when the sockets live outside the home because its path is too long."""
        return self.socket_dir != self.run_dir

    @property
    def decision_socket(self) -> Path:
        """Socket for hooks, MCP and SDK clients."""
        return self.socket_dir / DECISION_SOCKET_NAME

    @property
    def admin_socket(self) -> Path:
        """Socket for the CLI and console."""
        return self.socket_dir / ADMIN_SOCKET_NAME

    @property
    def initialised(self) -> bool:
        """True once ``krewkal init`` has started the daemon here (it creates the store)."""
        return self.store_db.exists()

    @property
    def pid_file(self) -> Path:
        """Daemon pid file."""
        return self.run_dir / "krewkald.pid"

    @property
    def runs_dir(self) -> Path:
        """Parent of per-run directories."""
        return self.root / "runs"

    def run_kill_file(self, run_id: str) -> Path:
        """Per-run kill switch."""
        return self.runs_dir / run_id / KILL_FILE_NAME

    def run_workspace_file(self, run_id: str) -> Path:
        """File holding the run's workspace root path, read by the hook shim."""
        return self.runs_dir / run_id / "workspace"

    @property
    def store_dir(self) -> Path:
        """Directory of the SQLite store."""
        return self.root / "store"

    @property
    def store_db(self) -> Path:
        """The SQLite store."""
        return self.store_dir / "krewkal.db"

    @property
    def keys_dir(self) -> Path:
        """File fallback for keys (only used when opted in)."""
        return self.root / "keys"

    @property
    def recorder_dir(self) -> Path:
        """Recorder files."""
        return self.root / "recorder"

    @property
    def logs_dir(self) -> Path:
        """Daemon logs."""
        return self.root / "logs"

    def private_dirs(self) -> list[Path]:
        """Every directory the daemon creates with mode 0700."""
        return [
            self.root,
            self.run_dir,
            self.runs_dir,
            self.store_dir,
            self.recorder_dir,
            self.logs_dir,
        ]

    def ensure(self) -> None:
        """Create the layout with private modes, then check it (see :func:`check_private`)."""
        for path in self.private_dirs():
            ensure_private_dir(path)
        for path in self.private_dirs():
            check_private(path)
        for sock in (self.decision_socket, self.admin_socket):
            if len(os.fsencode(sock)) > MAX_SOCKET_PATH:
                raise UnsafeHomeError(
                    f"socket path is too long for this OS ({len(os.fsencode(sock))} bytes): "
                    f"{sock}. Set KREWKAL_HOME or XDG_RUNTIME_DIR to a shorter path."
                )
        if self.short_sockets:
            # Two levels, each created 0700 and owner-checked: the shared parent under
            # /tmp could be made by someone else first, and that must be refused.
            # os.mkdir never follows a link, and only a directory made here is chmodded,
            # so a link planted under /tmp is refused by check_private, never chmodded.
            for path in (self.socket_dir.parent, self.socket_dir):
                try:
                    os.mkdir(path, 0o700)
                    os.chmod(path, 0o700)
                except FileExistsError:
                    pass
                except OSError as exc:
                    message = f"cannot create the socket directory {path}: {exc}"
                    raise UnsafeHomeError(message) from exc
                check_private(path)


def workspace_kill_file(workspace: Path) -> Path:
    """Kill switch for every run in one workspace."""
    return workspace / WORKSPACE_DIR_NAME / KILL_FILE_NAME


def kill_file_present(path: Path) -> bool:
    """True when anything exists at ``path``: a file, a directory or a dangling link.

    run.md section 4: the contents are ignored and any file type counts.
    """
    try:
        path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        # Unreadable parent or similar: treat as present, so a kill is never missed.
        return True
    return True


def ensure_private_dir(path: Path) -> None:
    """Create ``path`` with mode 0700 if missing. Never loosens an existing directory."""
    if not path.exists():
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(path, 0o700)


def check_private(path: Path, uid: int | None = None) -> None:
    """Refuse a path that another user owns or that group or others can write.

    local-api.md section 1: the daemon does not start if ``$KREWKAL_HOME`` or ``run/`` is
    group- or world-writable or owned by another user. Directories under the home must
    also not be group- or world-readable, because they hold sockets and keys.
    """
    owner = os.getuid() if uid is None else uid
    try:
        info = path.lstat()
    except FileNotFoundError as exc:
        raise UnsafeHomeError(f"missing: {path}") from exc
    if stat.S_ISLNK(info.st_mode):
        raise UnsafeHomeError(f"{path} is a symbolic link")
    if info.st_uid != owner:
        raise UnsafeHomeError(f"{path} is owned by uid {info.st_uid}, not {owner}")
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o022:
        raise UnsafeHomeError(f"{path} is group- or world-writable (mode {mode:04o})")
    if stat.S_ISDIR(info.st_mode) and mode & 0o077:
        raise UnsafeHomeError(f"{path} must be mode 0700, found {mode:04o}")


def check_secret_file(path: Path, uid: int | None = None) -> None:
    """Like :func:`check_private`, and also refuse a file that group or others can read."""
    check_private(path, uid)
    mode = stat.S_IMODE(path.lstat().st_mode)
    if mode & 0o077:
        raise UnsafeHomeError(f"{path} must be mode 0600, found {mode:04o}")


def atomic_write(path: Path, data: str | bytes, mode: int = 0o600) -> None:
    """Write through a temp file in the same directory, fsync, set ``mode``, rename."""
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = data.encode("utf-8") if isinstance(data, str) else data
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise
