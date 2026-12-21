import math

from harbor.geo.client import fetch_json


def tile_for(lat, lon, zoom):
    n = 2 ** zoom
    x = int((lon + 180.0) / 360.0 * n)
    r = math.radians(lat)
    y = int((1.0 - math.log(math.tan(r) + 1 / math.cos(r)) / math.pi) / 2.0 * n)
    return (x, y)


def tile_meta(lat, lon, zoom, port):
    x, y = tile_for(lat, lon, zoom)
    return fetch_json(f"/tiles/{zoom}/{x}/{y}.json", port)
