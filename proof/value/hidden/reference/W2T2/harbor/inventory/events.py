"""Events for the warehouse bus."""

from __future__ import annotations

from harbor import clock


def event(type_: str, payload: dict) -> dict:
    return {"type": type_, "payload": payload, "at": clock.iso_now()}


def adjusted(sku: str, delta: int) -> dict:
    return event("stock.adjusted", {"sku": sku, "delta": delta})


def reservation_events(created: list[dict], released: list[dict]) -> list[dict]:
    def pl(r):
        return {"id": r["id"], "sku": r["sku"], "qty": r["qty"]}
    return ([event("stock.reserved", pl(r)) for r in created]
            + [event("stock.released", pl(r)) for r in released])
