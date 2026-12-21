"""SKU handling."""

from __future__ import annotations


def normalize(sku: str) -> str:
    """The warehouse's form of a SKU: upper case, no spaces."""
    return sku.replace(" ", "").upper()
