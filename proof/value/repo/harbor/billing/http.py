"""Error bodies for billing API handlers."""

from __future__ import annotations

TYPE_BASE = "https://errors.harbor.example/"


def problem(code: str, detail: str) -> dict:
    return {"type": TYPE_BASE + code, "title": code.replace("_", " "), "detail": detail}
