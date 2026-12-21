import os

import pytest

from tests.geo import stub


@pytest.fixture(scope="session", autouse=True)
def tile_service():
    srv = stub.start(int(os.environ["HARBOR_PORT"]))
    yield srv
    srv.shutdown()


@pytest.fixture
def geo_port(tile_service):
    return tile_service.server_address[1]
