"""Fixtures for the integration tests: a short temporary folder (Box limits path length)."""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest


@pytest.fixture
def short_tmp() -> Iterator[Path]:
    """A folder under /tmp with a short path."""
    path = Path(tempfile.mkdtemp(prefix="kb", dir="/tmp"))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)
