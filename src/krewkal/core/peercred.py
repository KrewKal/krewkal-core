"""Credentials of the process at the other end of a Unix socket (local-api.md section 1).

- Linux: ``SO_PEERCRED`` gives ``struct ucred { pid_t pid; uid_t uid; gid_t gid; }``.
- macOS: ``LOCAL_PEERCRED`` at level ``SOL_LOCAL`` (0) gives ``struct xucred``, whose
  second field is the effective uid; ``LOCAL_PEERPID`` gives the pid.

Any other platform raises :class:`OSError`, which the daemon treats as a failed check
and closes the connection.
"""

from __future__ import annotations

import socket
import struct
import sys
from dataclasses import dataclass

_SOL_LOCAL = 0
_LOCAL_PEERCRED = 0x001
_LOCAL_PEERPID = 0x002
# struct xucred { u_int cr_version; uid_t cr_uid; short cr_ngroups; gid_t cr_groups[16]; }
_XUCRED = struct.Struct("=IIh2x16I")
_UCRED = struct.Struct("=iII")


@dataclass(frozen=True)
class PeerCred:
    """The peer's uid and, where the OS gives it, its pid."""

    uid: int
    pid: int | None


def peer_credentials(sock: socket.socket) -> PeerCred:
    """Read the peer credentials of a connected Unix stream socket."""
    if sys.platform.startswith("linux"):
        raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _UCRED.size)
        pid, uid, _gid = _UCRED.unpack(raw)
        return PeerCred(uid=uid, pid=pid or None)
    if sys.platform == "darwin":
        raw = sock.getsockopt(_SOL_LOCAL, _LOCAL_PEERCRED, _XUCRED.size)
        fields = _XUCRED.unpack(raw[: _XUCRED.size])
        uid = int(fields[1])
        pid: int | None
        try:
            raw_pid = sock.getsockopt(_SOL_LOCAL, _LOCAL_PEERPID, 4)
            pid = struct.unpack("=i", raw_pid)[0] or None
        except OSError:
            pid = None
        return PeerCred(uid=uid, pid=pid)
    raise OSError(f"peer credentials are not supported on {sys.platform}")
