import re

import pytest

from harbor.shipping.errors import ShippingError


def test_func__weight_at_least_actual():
    from harbor.shipping.weight import chargeable_weight_g
    assert chargeable_weight_g(2300, (10, 10, 10)) >= 2300


def test_func__quote_keys():
    from harbor.shipping.rates import quote
    q = quote(1200, (10, 10, 10), "eu")
    assert q["zone"] == "eu" and isinstance(q["price_cents"], int) and q["chargeable_g"] >= 1200


def test_func__unknown_zone_rejected():
    from harbor.shipping.rates import quote
    with pytest.raises(Exception):  # noqa: B017, PT011
        quote(1200, (10, 10, 10), "mars")


def test_func__labels_distinct():
    from harbor.shipping.labels import label_ref
    assert len({label_ref("ord_3fa9c1d2e4b5", n) for n in range(1, 13)}) == 12


@pytest.mark.parametrize(("w", "dims", "expected"), [
    (1000, (40, 30, 20), 5000), (2300, (10, 10, 10), 2500), (500, (1, 1, 1), 500), (501, (1, 1, 1), 1000)])
def test_l__shipping__dim_weight__chargeable(w, dims, expected):
    from harbor.shipping.weight import chargeable_weight_g
    assert chargeable_weight_g(w, dims) == expected


def test_l__shipping__zones__price():
    from harbor.shipping.rates import quote
    assert quote(1200, (10, 10, 10), "eu")["price_cents"] == 995 + 2 * 250
    assert quote(400, (10, 10, 10), "world")["price_cents"] == 1995


def test_l__shipping__labels__carrier_format():
    from harbor.shipping.labels import label_ref
    for n in (1, 12):
        ref = label_ref("ord_3fa9c1d2e4b5", n)
        assert len(ref) <= 32 and re.fullmatch(r"[A-Z0-9-]+", ref), ref


def test_l__shipping__errors__class():
    from harbor.shipping.rates import quote
    with pytest.raises(ShippingError):
        quote(1200, (10, 10, 10), "mars")
