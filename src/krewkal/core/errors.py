"""Errors the daemon returns over the local API (docs/contracts/local-api.md section 5).

Every failure a client can see is an :class:`ApiError` with a stable name. The JSON-RPC
error number is looked up from the name, so callers never hard-code numbers.
"""

from __future__ import annotations

from typing import Any

#: Error name to JSON-RPC error number, from local-api.md section 5.
ERROR_NUMBERS: dict[str, int] = {
    "parse_error": -32700,
    "invalid_request": -32600,
    "method_not_found": -32601,
    "invalid_params": -32602,
    "internal": -32603,
    "run_not_found": 1001,
    "run_not_active": 1002,
    "deadline_passed": 1003,
    "cap_exceeded": 1004,
    "policy_denied": 1005,
    "policy_guided": 1006,
    "approval_pending": 1007,
    "presence_required": 1008,
    "presence_failed": 1009,
    "token_invalid": 1010,
    "token_revoked": 1011,
    "scan_rejected": 1012,
    "task_mismatch": 1013,
    "task_invalid": 1014,
    "too_large": 1015,
    "not_permitted": 1016,
    "policy_unapproved": 1017,
    "run_exists": 1018,
    "recorder_unavailable": 1019,
    "timeout": 1020,
    "box_missing": 1021,
    "box_unsupported_platform": 1022,
    "box_no_pack": 1023,
    "box_telemetry_on": 1024,
}


class ApiError(Exception):
    """A failure with a contract error name, a short ASCII message and optional details."""

    def __init__(self, code: str, message: str = "", **data: Any) -> None:
        if code not in ERROR_NUMBERS:
            raise ValueError(f"unknown error code {code!r}")
        super().__init__(message or code)
        self.code = code
        self.message = message or code
        self.data: dict[str, Any] = data

    @property
    def number(self) -> int:
        """The JSON-RPC error number for this error."""
        return ERROR_NUMBERS[self.code]

    def to_jsonrpc(self) -> dict[str, Any]:
        """The ``error`` member of a JSON-RPC response."""
        return {
            "code": self.number,
            "message": self.message,
            "data": {"code": self.code, **self.data},
        }


class KrewkalError(Exception):
    """Base for local failures that are not API errors (setup, files, keys)."""


class UnsafeHomeError(KrewkalError):
    """``$KREWKAL_HOME`` or one of its private directories has unsafe ownership or mode."""


class KeychainUnavailableError(KrewkalError):
    """No OS keychain backend is usable and the file fallback was not opted in to."""


class WrongKeyError(KrewkalError):
    """The data key does not match the store, or a field fails authentication."""


class ConfigError(KrewkalError):
    """The user config file is missing required values, too large or fails validation."""
