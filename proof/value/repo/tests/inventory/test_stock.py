import pytest

from harbor.inventory.errors import InventoryError
from harbor.inventory.events import adjusted
from harbor.inventory.stock import adjust


def test_adjust():
    stock = {"AB-1": 2}
    assert adjust(stock, "ab-1", 3) == 5


def test_adjust_negative():
    with pytest.raises(InventoryError):
        adjust({}, "x", -1)


def test_adjusted_event():
    assert adjusted("AB-1", 1)["type"] == "stock.adjusted"
