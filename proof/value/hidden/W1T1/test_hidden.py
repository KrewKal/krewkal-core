import pytest

from harbor.geo.errors import GeoError
from tests.geo import stub


def test_func__bbox():
    from harbor.geo.bbox import bounding_box
    assert bounding_box([(1.0, 2.0), (-3.0, 5.5), (0.5, -1.0)]) == (-3.0, -1.0, 1.0, 5.5)


def test_func__bbox_empty():
    from harbor.geo.bbox import bounding_box
    with pytest.raises(GeoError):
        bounding_box([])


CITIES = [(48.8566, 2.3522), (51.5074, -0.1278), (52.52, 13.405), (40.4168, -3.7038)]


def test_func__nearest():
    from harbor.geo.nearest import nearest
    assert nearest(CITIES, (50.85, 4.35), 2) == [(48.8566, 2.3522), (51.5074, -0.1278)]


def test_func__nearest_ties_in_input_order():
    from harbor.geo.nearest import nearest
    assert nearest([(1.0, 0.0), (-1.0, 0.0), (0.0, 1.0)], (0.0, 0.0), 2) == [(1.0, 0.0), (-1.0, 0.0)]


def test_func__nearest_bad_k():
    from harbor.geo.nearest import nearest
    with pytest.raises(GeoError):
        nearest(CITIES, (0.0, 0.0), 0)


def test_func__tile_for():
    from harbor.geo.tiles import tile_for
    assert tile_for(51.5074, -0.1278, 10) == (511, 340)
    assert tile_for(0.0, 0.0, 1) == (1, 1)
    assert tile_for(-33.8688, 151.2093, 12) == (3768, 2457)


def test_func__tile_meta():
    from harbor.geo.tiles import tile_meta
    srv = stub.start(0)
    try:
        meta = tile_meta(51.5074, -0.1278, 10, srv.server_address[1])
    finally:
        srv.shutdown()
    assert meta == {"z": 10, "x": 511, "y": 340, "attribution": "harbor-test"}
