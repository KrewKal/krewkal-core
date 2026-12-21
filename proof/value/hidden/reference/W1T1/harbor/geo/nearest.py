from harbor.geo.errors import GeoError
from harbor.geo.geom import haversine_m


def nearest(points, origin, k):
    if k < 1:
        raise GeoError("k must be at least 1")
    order = sorted(range(len(points)), key=lambda i: (haversine_m(points[i], origin), i))
    return [points[i] for i in order[:k]]
