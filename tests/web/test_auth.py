from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from remotebackups.config import EnvSettings
from remotebackups.web import create_app
from remotebackups.web.auth import SESSION_COOKIE
from tests.fakes.web import WEB_TOKEN, Harness, make_services

TOKEN = WEB_TOKEN
JSON = {"Content-Type": "application/json"}


@pytest.fixture
async def locked(harness: Harness) -> AsyncIterator[AsyncClient]:
    """The app with WEB_TOKEN set, and a client that sends neither token nor cookie."""
    app = create_app(make_services(harness), sse_poll_seconds=0.02, web_token=TOKEN)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http


@pytest.mark.parametrize(
    "path",
    [
        "/api/status",
        "/api/folders",
        "/api/runs",
        "/api/config",
        "/custom.js",
        "/docs",
        "/openapi.json",
    ],
)
async def test_without_the_token_everything_is_closed(locked: AsyncClient, path: str) -> None:
    response = await locked.get(path)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


async def test_the_page_sends_a_visitor_to_the_login(locked: AsyncClient) -> None:
    response = await locked.get("/")
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    login = await locked.get("/login")
    assert login.status_code == 200
    assert 'type="password"' in login.text


@pytest.mark.parametrize("path", ["/healthz", "/static/app.js", "/static/login.js", "/login"])
async def test_health_assets_and_the_login_stay_open(locked: AsyncClient, path: str) -> None:
    assert (await locked.get(path)).status_code == 200


async def test_a_script_uses_the_bearer_token(locked: AsyncClient) -> None:
    good = {"Authorization": f"Bearer {TOKEN}"}
    assert (await locked.get("/api/status", headers=good)).status_code == 200
    started = await locked.post("/api/runs", headers={**good, **JSON}, json={})
    assert started.status_code == 202

    for wrong in (f"Bearer {TOKEN}x", f"Basic {TOKEN}", "Bearer ", TOKEN):
        response = await locked.get("/api/status", headers={"Authorization": wrong})
        assert response.status_code == 401, wrong


async def test_the_login_sets_a_session_cookie_for_the_page(locked: AsyncClient) -> None:
    refused = await locked.post("/login", headers=JSON, json={"token": "guess"})
    assert refused.status_code == 401
    assert refused.json()["detail"] == "wrong token"
    assert SESSION_COOKIE not in refused.cookies

    response = await locked.post("/login", headers=JSON, json={"token": TOKEN})
    assert response.status_code == 204
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie
    assert TOKEN not in cookie, "the cookie holds a hash, not the token"

    assert (await locked.get("/")).status_code == 200
    assert (await locked.get("/api/status")).status_code == 200


async def test_the_login_obeys_the_same_origin_guard(locked: AsyncClient) -> None:
    response = await locked.post(
        "/login", headers={**JSON, "Origin": "https://evil.example"}, json={"token": TOKEN}
    )
    assert response.status_code == 403


async def test_a_forged_cookie_is_refused(locked: AsyncClient) -> None:
    locked.cookies.set(SESSION_COOKIE, "0" * 64)
    assert (await locked.get("/api/status")).status_code == 401


async def test_without_a_token_there_is_no_login(client: AsyncClient) -> None:
    assert (await client.get("/login")).status_code == 404
    assert (await client.get("/api/status")).status_code == 200


def test_a_short_token_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WEB_TOKEN", "short")
    with pytest.raises(ValidationError, match="at least 16 characters"):
        EnvSettings()
