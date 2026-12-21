"""Distances and time rendering for geo results."""

from __future__ import annotations

import math
import time

EARTH_RADIUS_M = 6_371_000.0

Point = tuple[float, float]  # (lat, lon) in degrees


def haversine_m(a: Point, b: Point) -> float:
    """Great-circle distance in metres between two (lat, lon) points."""
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(h))


def render_local(epoch_s: int) -> str:
    """Render a timestamp in the process's local time, as shown in the ops console."""
    return time.strftime("%Y-%m-%d %H:%M:%S %z", time.localtime(epoch_s))
