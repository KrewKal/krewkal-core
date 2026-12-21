from harbor.geo.errors import GeoError


def bounding_box(points):
    if not points:
        raise GeoError("no points")
    lats = [p[0] for p in points]
    lons = [p[1] for p in points]
    return (min(lats), min(lons), max(lats), max(lons))
