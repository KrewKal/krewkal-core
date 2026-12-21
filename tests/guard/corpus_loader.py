"""Load the labelled corpus modules in proof/safety-corpus for the tests."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import ModuleType

CORPUS_DIR = Path(__file__).resolve().parents[2] / "proof" / "safety-corpus"


def load(name: str) -> ModuleType:
    """Import ``name`` from the corpus directory."""
    if str(CORPUS_DIR) not in sys.path:
        sys.path.insert(0, str(CORPUS_DIR))
    return importlib.import_module(name)
