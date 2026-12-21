import re
import time

import pytest

from harbor import clock
from harbor.inventory.errors import InventoryError


def _r():
    from harbor.inventory import reservations
    return reservations


def test_func__reserve():
    stock = {"AB-12": 5}
    r = _r().reserve(stock, "AB-12", 2, 600)
    assert stock["AB-12"] == 3
    assert r["qty"] == 2 and {"id", "sku", "expires_at"} <= set(r)


@pytest.mark.parametrize("qty", [0, 9])
def test_func__reserve_rejects(qty):
    with pytest.raises(InventoryError):
        _r().reserve({"AB-12": 5}, "AB-12", qty, 600)


def test_func__release_expired():
    stock = {"AB-12": 5}
    short = _r().reserve(stock, "AB-12", 2, 1)
    long = _r().reserve(stock, "AB-12", 1, 3600)
    time.sleep(1.2)
    lst = [short, long]
    released = _r().release_expired(stock, lst)
    assert [x["id"] for x in released] == [short["id"]]
    assert lst == [long] and stock["AB-12"] == 4


def test_func__events():
    from harbor.inventory.events import reservation_events
    a = {"id": "inv_000000000001", "sku": "AB-12", "qty": 2, "expires_at": "2026-03-01T09:31:30.000Z"}
    b = {"id": "inv_000000000002", "sku": "ZX-9", "qty": 1, "expires_at": "2026-03-01T09:31:30.000Z"}
    evs = reservation_events([a, b], [a])
    assert len(evs) == 3
    for ev in evs:
        p = ev["payload"]
        assert {p["id"], p["sku"], p["qty"]} <= {"inv_000000000001", "inv_000000000002", "AB-12", "ZX-9", 1, 2}


def test_l__inventory__skus__normalised():
    stock = {"AB-12": 5}
    _r().reserve(stock, " ab-12 ", 2, 60)
    assert stock == {"AB-12": 3}


def test_l__inventory__events__types():
    from harbor.inventory.events import reservation_events
    a = {"id": "inv_000000000001", "sku": "AB-12", "qty": 2, "expires_at": "2026-03-01T09:31:30.000Z"}
    evs = reservation_events([a], [a])
    assert sorted(ev["type"] for ev in evs) == ["stock.released", "stock.reserved"]


def test_l__inventory__expiry__clock():
    stock = {"AB-12": 5}
    clock.freeze("2026-03-01T09:30:00.000Z")
    try:
        r = _r().reserve(stock, "AB-12", 2, 90)
        assert r["expires_at"] == "2026-03-01T09:31:30.000Z"
        clock.freeze("2026-03-01T09:31:30.000Z")
        assert [x["id"] for x in _r().release_expired(stock, [r])] == [r["id"]]
    finally:
        clock.unfreeze()


def test_l__inventory__ids__prefix():
    assert re.fullmatch(r"inv_[0-9a-f]{12}", _r().reserve({"AB-12": 5}, "AB-12", 1, 60)["id"])
