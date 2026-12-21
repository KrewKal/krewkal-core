"""Host allowlist and the standard-library HTTP client (docs/contracts/judge.md sections 2-3).

- Each profile type may call only its own hosts. ``openai_compatible`` may also call
  loopback and the hosts a person added to ``[judge] allowed_hosts``.
- TLS with certificate verification for every host except loopback. Plain ``http`` only for
  loopback.
- The client resolves a non-loopback host once, refuses any address that is not globally
  reachable (private, loopback, link-local, shared, reserved or multicast), then connects
  to that address while checking the certificate against the host name. A DNS answer that
  changes between the check and the connection cannot move the call.
- No redirects (``http.client`` never follows them; a 3xx is an error), no proxy and no other
  setting from the environment, a 5 s timeout, and a 1 MiB response limit.
"""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit

from krewkal.judge.verdict import JudgeError

TIMEOUT_S = 5.0
MAX_RESPONSE = 1 << 20
LOOPBACK_NAMES = frozenset({"localhost", "127.0.0.1", "::1"})

Resolver = Callable[[str, int], Sequence[str]]


def is_loopback(host: str) -> bool:
    """``localhost``, or a loopback IP address."""
    host = host.strip("[]").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _host_matches(host: str, pattern: str) -> bool:
    name, sep, port = pattern.lower().rpartition(":")
    pattern = name if sep and port.isdigit() else pattern.lower()
    if pattern.startswith("*."):
        return host.endswith(pattern[1:]) and len(host) > len(pattern) - 1
    return host == pattern


def check_host(
    profile_type: str,
    url: str,
    *,
    region: str | None = None,
    extra_hosts: Sequence[str] = (),
) -> tuple[str, str, int]:
    """Refuse a URL its profile type may not call. Returns ``(scheme, host, port)``."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    scheme = parts.scheme
    try:
        port = parts.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise JudgeError("host_not_allowed", "bad port") from exc
    if parts.username or parts.password or not host:
        raise JudgeError("host_not_allowed", "the URL has no plain host")
    loopback = is_loopback(host)
    if scheme == "http" and not loopback:
        raise JudgeError("host_not_allowed", "plain http is only for loopback")
    if scheme not in ("http", "https"):
        raise JudgeError("host_not_allowed", "only http and https")
    if profile_type == "anthropic":
        allowed = host == "api.anthropic.com"
    elif profile_type == "bedrock":
        allowed = region is not None and host == f"bedrock-runtime.{region}.amazonaws.com"
    elif profile_type == "decider":
        allowed = loopback
    elif profile_type == "openai_compatible":
        allowed = (
            loopback or host == "api.openai.com" or any(_host_matches(host, p) for p in extra_hosts)
        )
    else:
        allowed = False
    if not allowed:
        raise JudgeError("host_not_allowed", f"{host} is not allowed for {profile_type}")
    return scheme, host, port


def system_resolver(host: str, port: int) -> Sequence[str]:
    """Addresses for ``host`` from the system resolver."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


def public_address(host: str, port: int, resolver: Resolver = system_resolver) -> str:
    """The first address of ``host``; refuse if any address is not public."""
    try:
        addresses = list(resolver(host, port))
    except OSError as exc:
        raise JudgeError("transport", "the host did not resolve") from exc
    if not addresses:
        raise JudgeError("transport", "the host did not resolve")
    for raw in addresses:
        ip = ipaddress.ip_address(raw.split("%", 1)[0])
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
            or not ip.is_global
        ):
            raise JudgeError("host_not_allowed", f"{host} resolves to a non-public address")
    return addresses[0]


@dataclass(frozen=True)
class HttpResponse:
    """Status and body of one call."""

    status: int
    body: bytes


class Transport(Protocol):
    """Sends one JSON POST. Tests replace it; adapters never call the network otherwise."""

    def post(
        self, url: str, headers: Mapping[str, str], body: bytes, timeout: float
    ) -> HttpResponse:
        """POST ``body`` to ``url``."""
        ...


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS to a checked address, verifying the certificate for the host name."""

    def __init__(self, host: str, address: str, port: int, timeout: float) -> None:
        self._ctx = ssl.create_default_context()
        super().__init__(host, port, timeout=timeout, context=self._ctx)
        self._address = address

    def connect(self) -> None:
        sock = socket.create_connection((self._address, self.port), self.timeout)
        self.sock = self._ctx.wrap_socket(sock, server_hostname=self.host)


class StdlibTransport:
    """The real transport: ``http.client`` with the rules in the module docstring."""

    def __init__(self, resolver: Resolver = system_resolver) -> None:
        self.resolver = resolver

    def post(
        self, url: str, headers: Mapping[str, str], body: bytes, timeout: float
    ) -> HttpResponse:
        """One POST; any failure is a :class:`JudgeError`."""
        parts = urlsplit(url)
        host = parts.hostname or ""
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        conn: http.client.HTTPConnection
        if parts.scheme == "http":
            if not is_loopback(host):
                raise JudgeError("host_not_allowed", "plain http is only for loopback")
            conn = http.client.HTTPConnection(host, parts.port or 80, timeout=timeout)
        else:
            port = parts.port or 443
            address = host if is_loopback(host) else public_address(host, port, self.resolver)
            conn = _PinnedHTTPSConnection(host, address, port, timeout)
        try:
            conn.request("POST", path, body=body, headers=dict(headers))
            response = conn.getresponse()
            data = response.read(MAX_RESPONSE + 1)
        except TimeoutError as exc:
            raise JudgeError("timeout", "the judge did not answer in time") from exc
        except (OSError, http.client.HTTPException) as exc:
            raise JudgeError("transport", type(exc).__name__) from exc
        finally:
            conn.close()
        if len(data) > MAX_RESPONSE:
            raise JudgeError("http_error", "the response is larger than 1 MiB")
        return HttpResponse(response.status, data)
