import os

import pytest


def pytest_configure(config):
    if os.environ.get("HARBOR_CHECK") != "1":
        raise pytest.UsageError(
            "harbor tests need the check environment: run them with "
            "`python3 tools/check.py <module>` (see README.md)")
