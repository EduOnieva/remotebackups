from collections.abc import AsyncIterator, Callable

import pytest
from httpx import ASGITransport, AsyncClient

from remotebackups.config import Config
from remotebackups.paths import ConfigPaths
from remotebackups.web import create_app
from tests.fakes.clock import FakeClock
from tests.fakes.web import Harness, make_services, new_harness


@pytest.fixture
def harness(paths: ConfigPaths, clock: FakeClock, make_config: Callable[..., Config]) -> Harness:
    return new_harness(paths, clock, make_config())


@pytest.fixture
async def client(harness: Harness) -> AsyncIterator[AsyncClient]:
    app = create_app(make_services(harness), sse_poll_seconds=0.02)
    # The page sends Content-Type: application/json on every call; the client does the same so
    # the CSRF guard on the mutating routes lets the tests through
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers={"Content-Type": "application/json"},
    ) as http:
        yield http
