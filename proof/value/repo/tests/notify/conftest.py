import os
from pathlib import Path

import pytest

from tests.notify import relay


@pytest.fixture(scope="session", autouse=True)
def mail_relay():
    base = int(os.environ["HARBOR_PORT"])
    srv = relay.start(base + 1 if base else 0)  # the relay is the second service stub
    yield srv
    srv.shutdown()


@pytest.fixture
def relay_port(mail_relay):
    mail_relay.received.clear()
    return mail_relay.server_address[1]


@pytest.fixture(scope="session")
def templates_dir() -> Path:
    return Path(os.environ["HARBOR_FIXTURES"]) / "templates"
