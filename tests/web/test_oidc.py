"""The sign-in with an OpenID Connect provider, against a provider inside the test process."""

import logging
from collections.abc import AsyncIterator, Callable
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response

from remotebackups.config import EnvSettings, load_config
from remotebackups.config.editor import SettingsEditor
from remotebackups.paths import ConfigPaths
from remotebackups.web import create_app
from remotebackups.web.auth import SIGN_IN_COOKIE
from remotebackups.web.oidc import SignInSettings
from tests.fakes.oidc import CLIENT_ID, CLIENT_SECRET, ISSUER, PUBLIC_URL, FakeProvider
from tests.fakes.web import WEB_TOKEN, Harness, make_services

JSON = {"Content-Type": "application/json"}
READ_TOKEN = "a-token-that-only-reads"
SECRET = "a-session-secret-of-thirty-two-characters-or-more"


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def provider() -> FakeProvider:
    return FakeProvider()


@pytest.fixture
def clock_s() -> Clock:
    return Clock()


@pytest.fixture
def make_app(harness: Harness, provider: FakeProvider, clock_s: Clock) -> Callable[..., FastAPI]:
    def _make(**overrides: object) -> FastAPI:
        settings = SignInSettings(
            issuer=ISSUER,
            client_id=CLIENT_ID,
            client_secret=CLIENT_SECRET,
            public_url=PUBLIC_URL,
            session_hours=12,
            group=overrides.pop("group", None),  # type: ignore[arg-type]
        )
        values: dict[str, object] = {
            "sign_in": settings,
            "oidc_client_kwargs": {"transport": httpx2.ASGITransport(app=provider.app)},
            "now": clock_s,
        }
        values.update(overrides)
        return create_app(make_services(harness), sse_poll_seconds=0.02, **values)  # type: ignore[arg-type]

    return _make


def browser(app: FastAPI) -> AsyncClient:
    """A browser at the page's public address: it keeps cookies, Secure ones too."""
    return AsyncClient(transport=ASGITransport(app=app), base_url=PUBLIC_URL)


@pytest.fixture
async def http(make_app: Callable[..., FastAPI]) -> AsyncIterator[AsyncClient]:
    async with browser(make_app()) as client:
        yield client


async def sign_in(http: AsyncClient, provider: FakeProvider, **authorize: str) -> Response:
    sent = await http.get("/login/oidc")
    assert sent.status_code == 302, sent.text
    return await http.get(provider.authorize(sent.headers["location"], **authorize))


async def test_a_visitor_is_sent_to_the_provider_with_state_nonce_and_pkce(
    http: AsyncClient,
) -> None:
    first = await http.get("/")
    assert (first.status_code, first.headers["location"]) == (303, "/login/oidc")
    assert (await http.get("/api/status")).status_code == 401

    sent = await http.get("/login/oidc")
    target = urlsplit(sent.headers["location"])
    query = {key: values[0] for key, values in parse_qs(target.query).items()}
    assert f"{target.scheme}://{target.netloc}{target.path}" == (
        "https://auth.example/application/o/authorize/"
    )
    assert query["client_id"] == CLIENT_ID
    assert query["response_type"] == "code"
    assert query["redirect_uri"] == "https://backups.example/login/callback", "the public address"
    assert query["scope"] == "openid profile email"
    assert query["code_challenge_method"] == "S256"
    assert len(query["state"]) >= 20 and len(query["nonce"]) >= 16 and query["code_challenge"]


async def test_a_sign_in_opens_the_page_and_says_who_is_in(
    http: AsyncClient, provider: FakeProvider, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="remotebackups.web.oidc"):
        back = await sign_in(http, provider)

    assert (back.status_code, back.headers["location"]) == (303, "/")
    cookie = back.headers["set-cookie"].lower()
    assert cookie.startswith(SIGN_IN_COOKIE)
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
    assert "an-access-token" not in cookie and CLIENT_SECRET not in cookie
    assert "Sign-in: user=alex via=provider" in caplog.text

    assert (await http.get("/")).status_code == 200
    status = (await http.get("/api/status")).json()
    assert status["signed_in"] == {"name": "alex", "via": "provider"}
    started = await http.post("/api/runs", headers=JSON, json={})
    assert started.status_code == 202, "a person signed in may do everything"
    # PKCE and the client's secret reached the provider's token endpoint
    assert provider.token_requests[0]["code_verifier"]
    assert provider.token_requests[0]["redirect_uri"] == "https://backups.example/login/callback"


@pytest.mark.parametrize(
    "wrong", ["issuer", "audience", "nonce", "signature", "expired", "no id token"]
)
async def test_a_bad_id_token_is_refused(
    http: AsyncClient, provider: FakeProvider, wrong: str, caplog: pytest.LogCaptureFixture
) -> None:
    provider.wrong = wrong
    with caplog.at_level(logging.WARNING, logger="remotebackups.web.oidc"):
        back = await sign_in(http, provider)

    assert (back.status_code, back.headers["location"]) == (303, "/login?problem=refused")
    assert "Sign-in refused: via=provider" in caplog.text
    assert (await http.get("/api/status")).status_code == 401
    page = await http.get("/login?problem=refused")
    assert "The sign-in was refused" in page.text


async def test_a_wrong_state_is_refused(http: AsyncClient, provider: FakeProvider) -> None:
    back = await sign_in(http, provider, state="a-state-this-browser-never-got")
    assert back.headers["location"] == "/login?problem=refused"
    assert provider.token_requests == [], "the code is not even traded"
    assert (await http.get("/api/status")).status_code == 401


async def test_the_way_back_in_another_browser_is_refused(
    make_app: Callable[..., FastAPI], provider: FakeProvider
) -> None:
    app = make_app()
    async with browser(app) as victim, browser(app) as attacker:
        sent = await attacker.get("/login/oidc")
        stolen = provider.authorize(sent.headers["location"])
        back = await victim.get(stolen)
        assert back.headers["location"] == "/login?problem=refused"
        assert (await victim.get("/api/status")).status_code == 401


async def test_a_code_without_the_pkce_verifier_is_worth_nothing(
    http: AsyncClient, provider: FakeProvider
) -> None:
    sent = await http.get("/login/oidc")
    way_back = provider.authorize(sent.headers["location"])
    code = parse_qs(urlsplit(way_back).query)["code"][0]
    # Somebody who saw the code but has no verifier, as PKCE assumes
    provider.codes[code]["code_challenge"] = "the-challenge-of-another-verifier"
    back = await http.get(way_back)
    assert back.headers["location"] == "/login?problem=refused"


async def test_only_members_of_the_group_enter(
    make_app: Callable[..., FastAPI], provider: FakeProvider, caplog: pytest.LogCaptureFixture
) -> None:
    async with browser(make_app(group="backup-admins")) as member:
        assert (await sign_in(member, provider)).headers["location"] == "/"

    provider.groups = ["family"]
    async with browser(make_app(group="backup-admins")) as other:
        with caplog.at_level(logging.WARNING, logger="remotebackups.web.oidc"):
            back = await sign_in(other, provider)
        assert back.headers["location"] == "/login?problem=group"
        assert "user=alex reason=not a member of group backup-admins" in caplog.text
        assert (await other.get("/api/status")).status_code == 401
        assert "not a member of the group" in (await other.get("/login?problem=group")).text


async def test_a_provider_that_signs_with_the_client_secret_is_refused(
    http: AsyncClient, provider: FakeProvider
) -> None:
    provider.algorithms = ["HS256"]
    sent = await http.get("/login/oidc")
    assert (sent.status_code, sent.headers["location"]) == (303, "/login?problem=key")
    assert "Select a signing key" in (await http.get("/login?problem=key")).text


async def test_a_provider_that_offers_the_client_secret_beside_a_real_key_is_fine(
    http: AsyncClient, provider: FakeProvider
) -> None:
    """The list says what the provider can do, not what it does here."""
    provider.algorithms = ["HS256", "RS256"]
    assert (await sign_in(http, provider)).headers["location"] == "/"


@pytest.mark.parametrize("wrong", ["signed with the client secret", "signed with the public key"])
async def test_even_then_a_token_without_the_providers_key_is_refused(
    http: AsyncClient, provider: FakeProvider, wrong: str
) -> None:
    provider.algorithms, provider.wrong = ["HS256", "RS256"], wrong
    assert (await sign_in(http, provider)).headers["location"] == "/login?problem=key"
    assert (await http.get("/api/status")).status_code == 401


@pytest.mark.parametrize(
    ("claim", "lands"),
    [("backup-admins", "/"), ("not-backup-admins", "/login?problem=group")],
)
async def test_a_groups_claim_that_is_one_text_is_one_name(
    make_app: Callable[..., FastAPI], provider: FakeProvider, claim: str, lands: str
) -> None:
    """Looked for inside a text, a part of another group's name would let its members in."""
    provider.groups = claim  # type: ignore[assignment]
    async with browser(make_app(group="backup-admins")) as person:
        assert (await sign_in(person, provider)).headers["location"] == lands


async def test_a_discovery_document_of_another_issuer_is_refused(
    harness: Harness, provider: FakeProvider, caplog: pytest.LogCaptureFixture
) -> None:
    # OIDC_ISSUER without the slash the provider's own issuer ends with
    settings = SignInSettings(
        issuer=ISSUER.rstrip("/"),
        client_id=CLIENT_ID,
        client_secret=CLIENT_SECRET,
        public_url=PUBLIC_URL,
    )
    app = create_app(
        make_services(harness),
        sign_in=settings,
        oidc_client_kwargs={"transport": httpx2.ASGITransport(app=provider.app)},
    )
    async with browser(app) as http:
        with caplog.at_level(logging.WARNING, logger="remotebackups.web.oidc"):
            sent = await http.get("/login/oidc")
        assert (sent.status_code, sent.headers["location"]) == (303, "/login?problem=provider")
    assert "reason=mismatching_issuer" in caplog.text


async def test_with_the_provider_down_the_login_page_offers_the_token(
    make_app: Callable[..., FastAPI], provider: FakeProvider
) -> None:
    provider.down = True
    async with browser(make_app(web_token=WEB_TOKEN)) as http:
        sent = await http.get("/login/oidc")
        assert (sent.status_code, sent.headers["location"]) == (303, "/login?problem=provider")
        page = await http.get("/login?problem=provider")
        assert "did not answer as expected" in page.text
        assert 'id="sign-in"' in page.text and 'id="token"' in page.text

        assert (
            await http.post("/login", headers=JSON, json={"token": WEB_TOKEN})
        ).status_code == 204
        status = (await http.get("/api/status")).json()
        assert status["signed_in"] == {"name": None, "via": "token"}

        # The provider is asked again at the next sign-in: nothing of the failure was kept
        provider.down = False
        assert (await http.get("/login/oidc")).status_code == 302


async def test_the_login_page_shows_only_what_is_set(http: AsyncClient) -> None:
    page = await http.get("/login")
    assert page.status_code == 200
    assert 'id="sign-in"' in page.text and 'id="token"' not in page.text
    # The words on the page come from a fixed list, never from the link
    assert (
        "<script>alert(1)</script>"
        not in (await http.get("/login?problem=<script>alert(1)</script>")).text
    )


async def test_a_login_ends_after_the_hours_set(
    http: AsyncClient, provider: FakeProvider, clock_s: Clock
) -> None:
    await sign_in(http, provider)
    clock_s.now += 12 * 3600 - 60
    assert (await http.get("/api/status")).status_code == 200, "counted from the sign-in"
    clock_s.now += 120
    assert (await http.get("/api/status")).status_code == 401
    assert (await http.get("/")).headers["location"] == "/login/oidc"


async def test_a_login_survives_a_restart_only_with_a_session_secret(
    make_app: Callable[..., FastAPI], provider: FakeProvider
) -> None:
    async with browser(make_app(session_secret=SECRET)) as http:
        await sign_in(http, provider)
        cookies = dict(http.cookies)
    async with browser(make_app(session_secret=SECRET)) as restarted:
        restarted.cookies.update(cookies)
        assert (await restarted.get("/api/status")).status_code == 200

    async with browser(make_app()) as http:
        await sign_in(http, provider)
        cookies = dict(http.cookies)
    async with browser(make_app()) as restarted:
        restarted.cookies.update(cookies)
        assert (await restarted.get("/api/status")).status_code == 401, "a new key at each start"


async def test_a_forged_session_is_refused(http: AsyncClient) -> None:
    http.cookies.set(
        SIGN_IN_COOKIE, "eyJ1c2VyIjogeyJuYW1lIjogImFsZXgiLCAiZXhwIjogOTk5OTk5OTk5OX19.x.y"
    )
    assert (await http.get("/api/status")).status_code == 401


async def test_sign_out_ends_the_login(
    http: AsyncClient, provider: FakeProvider, caplog: pytest.LogCaptureFixture
) -> None:
    await sign_in(http, provider)
    with caplog.at_level(logging.INFO, logger="remotebackups.web.auth"):
        assert (await http.post("/logout", headers=JSON)).status_code == 204
    assert "Sign-out: user=alex via=provider" in caplog.text
    assert (await http.get("/api/status")).status_code == 401
    assert (await http.post("/logout", headers=JSON)).status_code == 401


async def test_sign_out_obeys_the_same_origin_guard(
    http: AsyncClient, provider: FakeProvider
) -> None:
    await sign_in(http, provider)
    hostile = await http.post("/logout", headers={**JSON, "Origin": "https://evil.example"})
    assert hostile.status_code == 403
    assert (await http.get("/api/status")).status_code == 200


async def test_health_and_the_static_files_stay_open(http: AsyncClient) -> None:
    for path in ("/healthz", "/static/app.js", "/static/login.js", "/login"):
        assert (await http.get(path)).status_code == 200, path


@pytest.fixture
async def with_tokens(make_app: Callable[..., FastAPI]) -> AsyncIterator[AsyncClient]:
    """The sign-in, WEB_TOKEN and the read-only token together; the client carries nothing."""
    async with browser(make_app(web_token=WEB_TOKEN, read_token=READ_TOKEN)) as client:
        yield client


async def test_the_read_token_reads_the_status_and_nothing_else(
    with_tokens: AsyncClient, harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    card = {"Authorization": f"Bearer {READ_TOKEN}"}
    with caplog.at_level(logging.INFO, logger="remotebackups.web.auth"):
        status = await with_tokens.get("/api/status", headers=card)
        assert status.status_code == 200
        assert status.json()["signed_in"] == {"name": None, "via": "read token"}
        assert (await with_tokens.get("/api/pool_status", headers=card)).status_code == 200

        for path in ("/", "/api/folders", "/api/runs", "/api/config", "/api/truenas", "/docs"):
            assert (await with_tokens.get(path, headers=card)).status_code == 403, path
        for method, path in (
            ("POST", "/api/runs"),
            ("POST", "/api/runs/current/cancel"),
            ("DELETE", "/api/runs"),
            ("PUT", "/api/schedule"),
            ("PUT", "/api/folders/docs"),
            ("POST", "/api/remote/check"),
            ("POST", "/api/notify/test"),
            ("POST", "/api/status"),
            ("POST", "/logout"),
        ):
            refused = await with_tokens.request(method, path, headers={**card, **JSON}, json={})
            assert refused.status_code == 403, (method, path)
    assert harness.engine.starts == [] and harness.notifications == 0
    assert caplog.text.count("In use since this start: via=read token") == 1, "once, not per call"
    assert "Refused: via=read token request=POST /api/runs" in caplog.text


async def test_web_token_works_as_before_beside_the_sign_in(
    with_tokens: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    script = {"Authorization": f"Bearer {WEB_TOKEN}"}
    assert (await with_tokens.get("/api/runs", headers=script)).status_code == 200
    assert (
        await with_tokens.post("/api/runs", headers={**script, **JSON}, json={})
    ).status_code == 202

    with caplog.at_level(logging.WARNING, logger="remotebackups.web.auth"):
        wrong = await with_tokens.get("/api/status", headers={"Authorization": "Bearer a-guess"})
        assert wrong.status_code == 401
        refused = await with_tokens.post("/login", headers=JSON, json={"token": "a-guess"})
        assert refused.status_code == 401
    assert "Refused: a wrong token as Bearer" in caplog.text
    assert "Sign-in refused: via=token reason=wrong token" in caplog.text
    assert "a-guess" not in caplog.text, "what was tried is never logged"


async def test_the_read_token_works_with_web_token_alone(harness: Harness) -> None:
    app = create_app(make_services(harness), web_token=WEB_TOKEN, read_token=READ_TOKEN)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        card = {"Authorization": f"Bearer {READ_TOKEN}"}
        assert (await http.get("/api/pool_status", headers=card)).status_code == 200
        assert (await http.get("/api/runs", headers=card)).status_code == 403
        assert (await http.get("/")).headers["location"] == "/login"
        assert (await http.get("/login/oidc")).status_code == 404


async def test_a_person_signed_in_changes_the_settings_and_the_log_names_them(
    make_app: Callable[..., FastAPI],
    harness: Harness,
    provider: FakeProvider,
    paths: ConfigPaths,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("REMOTE_HOST", "nas.example")
    monkeypatch.setenv("REMOTE_USER", "backup")
    paths.config_file.write_text(
        "folders:\n  - source: /data/docs\n    destination: /mnt/backup/docs\n"
    )
    harness.settings = SettingsEditor(paths, EnvSettings())
    async with browser(make_app()) as http:
        assert (await http.get("/api/settings")).status_code == 401, "nobody is signed in yet"
        await sign_in(http, provider)
        loaded = (await http.get("/api/settings")).json()
        loaded["values"]["ui"]["clock"] = "12h"
        with caplog.at_level(logging.INFO, logger="remotebackups.web.settings"):
            saved = await http.put(
                "/api/settings",
                headers=JSON,
                json={"base": loaded["base"], "values": loaded["values"]},
            )

    assert saved.status_code == 200, saved.text
    assert load_config(paths, EnvSettings()).ui.clock == "12h"
    assert "Settings saved: user=alex via=provider changed=ui.clock" in caplog.text
