"""Client for the tile service."""

from __future__ import annotations

import json
import urllib.request


def fetch_json(path: str, port: int, host: str = "127.0.0.1", timeout: float = 5.0) -> dict:
    """GET http://<host>:<port><path> and decode the JSON body."""
    with urllib.request.urlopen(f"http://{host}:{port}{path}", timeout=timeout) as resp:  # noqa: S310
        return json.loads(resp.read().decode())
