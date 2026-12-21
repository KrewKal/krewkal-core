from harbor.geo.client import fetch_json


def test_health(geo_port):
    assert fetch_json("/health", geo_port) == {"ok": True}
