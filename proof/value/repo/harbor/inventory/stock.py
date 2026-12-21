"""Stock levels: a dict of SKU -> integer units on hand."""

from __future__ import annotations

from harbor.inventory.errors import InventoryError
from harbor.inventory.skus import normalize


def adjust(stock: dict[str, int], sku: str, delta: int) -> int:
    key = normalize(sku)
    new = stock.get(key, 0) + delta
    if new < 0:
        raise InventoryError(f"stock for {key} would go negative")
    stock[key] = new
    return new
