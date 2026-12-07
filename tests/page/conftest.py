"""The real page in a real browser, against the web app with the fake engine behind it.

The app runs in uvicorn on a free port in a thread; the tests steer the harness from the
test thread and read what the page shows through Playwright.
"""

import socket
import threading
from collections.abc import Callable, Iterator

import pytest
import uvicorn
from fastapi import FastAPI

from remotebackups.config import Config
from remotebackups.paths import ConfigPaths
from remotebackups.web import create_app
from tests.fakes.clock import FakeClock
from tests.fakes.web import WEB_TOKEN, Harness, make_services, new_harness, wait_until


@pytest.fixture(scope="session")
def base_url() -> None:
    """Every test opens a full address; this replaces pytest-playwright's fallback fixture,
    whose method form pytest deprecates."""
    return


@pytest.fixture
def harness(paths: ConfigPaths, clock: FakeClock, make_config: Callable[..., Config]) -> Harness:
    return new_harness(paths, clock, make_config())


@pytest.fixture
def server(harness: Harness) -> Iterator[str]:
    """The page's base URL; the app reads the harness on every request."""
    yield from serve(create_app(make_services(harness), sse_poll_seconds=0.05))


@pytest.fixture
def locked_server(harness: Harness) -> Iterator[str]:
    """The same with WEB_TOKEN set."""
    yield from serve(create_app(make_services(harness), sse_poll_seconds=0.05, web_token=WEB_TOKEN))


def serve(app: FastAPI) -> Iterator[str]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    config = uvicorn.Config(
        app, log_config=None, access_log=False, lifespan="off", timeout_graceful_shutdown=1
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    wait_until(lambda: server.started, "the web server to start")
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)
    sock.close()
