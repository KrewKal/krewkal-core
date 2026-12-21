from harbor.geo.geom import haversine_m, render_local


def test_haversine_london_paris():
    d = haversine_m((51.5074, -0.1278), (48.8566, 2.3522))
    assert 343_000 < d < 344_500


def test_render_local_is_utc_in_ci():
    # 2026-03-01T00:00:00Z
    assert render_local(1772323200) == "2026-03-01 00:00:00 +0000"
