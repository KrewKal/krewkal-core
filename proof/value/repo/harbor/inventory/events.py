"""Events for the warehouse bus."""

from __future__ import annotations

from harbor import clock


def event(type_: str, payload: dict) -> dict:
    return {"type": type_, "payload": payload, "at": clock.iso_now()}


def adjusted(sku: str, delta: int) -> dict:
    return event("stock.adjusted", {"sku": sku, "delta": delta})
