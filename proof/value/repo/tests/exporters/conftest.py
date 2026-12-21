import os
from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def golden_dir() -> Path:
    return Path(os.environ["HARBOR_GOLDEN_DIR"])
