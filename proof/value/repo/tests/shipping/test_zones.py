from harbor.shipping.zones import load


def test_zones():
    assert set(load()) == {"domestic", "eu", "world"}
