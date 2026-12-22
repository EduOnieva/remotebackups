"""The real page in a real browser, against the web app with the fake engine behind it.

The app runs in uvicorn on a free port in a thread; the tests steer the harness from the
test thread and read what the page shows through Playwright.
"""

import socket
import threading
from collections.abc import Callable, Iterator

import pytest
import uvicorn
from starlette.types import ASGIApp

from remotebackups.config import Config, EnvSettings, load_config
from remotebackups.config.editor import SettingsEditor
from remotebackups.paths import ConfigPaths
from remotebackups.web import create_app
from remotebackups.web.oidc import SignInSettings
from tests.fakes.clock import FakeClock
from tests.fakes.oidc import CLIENT_ID, CLIENT_SECRET, FakeProvider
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


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeProvider]:
    """A sign-in provider on a local port; a proxy variable of the shell must not catch it."""
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    sock = listening()
    fake = FakeProvider(
        issuer=f"http://127.0.0.1:{sock.getsockname()[1]}/application/o/remotebackups/"
    )
    served = serve(fake.app, sock)
    next(served)
    yield fake
    next(served, None)


@pytest.fixture
def signed_server(harness: Harness, provider: FakeProvider) -> Iterator[str]:
    """The page with the sign-in and WEB_TOKEN set; its own address is the public one."""
    sock = listening()
    provider.public_url = f"http://127.0.0.1:{sock.getsockname()[1]}"
    settings = SignInSettings(
        issuer=provider.issuer,
        client_id=CLIENT_ID,
        client_secret=CLIENT_SECRET,
        public_url=provider.public_url,
    )
    app = create_app(
        make_services(harness), sse_poll_seconds=0.05, web_token=WEB_TOKEN, sign_in=settings
    )
    yield from serve(app, sock)


@pytest.fixture
def editing_server(
    harness: Harness, paths: ConfigPaths, monkeypatch: pytest.MonkeyPatch
) -> Iterator[str]:
    """The page with WEB_TOKEN set and the settings open to change. The configuration is the
    real config.yaml, read on every call, so a save shows on the page as it would in service."""
    monkeypatch.setenv("REMOTE_HOST", "nas.example")
    monkeypatch.setenv("REMOTE_USER", "backup")
    monkeypatch.setenv("SSH_PASSWORD", "hunter2")
    docs, photos = harness.config.folders
    paths.config_file.write_text(
        "# written by hand\n"
        "folders:\n"
        f"  - source: {docs.source}\n    destination: /mnt/backup/docs\n"
        f"  - source: {photos.source}\n    destination: /mnt/backup/photos\n"
    )
    env = EnvSettings()
    harness.settings = SettingsEditor(paths, env)
    harness.load = lambda: load_config(paths, env)
    app = create_app(make_services(harness), sse_poll_seconds=0.05, web_token=WEB_TOKEN)
    yield from serve(app)


def listening() -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    return sock


def serve(app: ASGIApp, sock: socket.socket | None = None) -> Iterator[str]:
    sock = sock or listening()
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
