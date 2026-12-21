from datetime import timedelta

from harbor import clock
from harbor.inventory import core
from harbor.inventory.errors import InventoryError
from harbor.inventory.skus import normalize


def reserve(stock, sku, qty, ttl_s):
    key = normalize(sku)
    if qty < 1 or stock.get(key, 0) < qty:
        raise InventoryError("cannot reserve")
    stock[key] -= qty
    return {"id": core.new_id(), "sku": key, "qty": qty,
            "expires_at": clock.iso(clock.now() + timedelta(seconds=ttl_s))}


def release_expired(stock, reservations):
    now = clock.iso_now()
    gone = [r for r in reservations if r["expires_at"] <= now]
    for r in gone:
        stock[r["sku"]] = stock.get(r["sku"], 0) + r["qty"]
        reservations.remove(r)
    return gone
