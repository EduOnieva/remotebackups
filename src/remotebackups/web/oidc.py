"""Sign-in with an OpenID Connect provider, such as Authentik.

Authlib does the checks that matter: state, nonce, PKCE, and the ID token's signature,
issuer and audience. What is left here is the wiring: where the browser is sent, what the
session keeps, and which sentence the login page shows when a sign-in is refused. The
provider is asked only when somebody signs in, never at start: it may be down.
"""

import logging
from dataclasses import dataclass
from typing import Any

from authlib.integrations.base_client import OAuthError
from authlib.integrations.starlette_client import OAuth, StarletteOAuth2App
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

logger = logging.getLogger(__name__)

router = APIRouter()

CALLBACK_PATH = "/login/callback"
# What the login page says after a failed sign-in; the query string carries only the key,
# so a link cannot put its own words on the page
PROBLEMS = {
    "provider": "The sign-in provider did not answer as expected. Try again, or use the token.",
    "refused": "The sign-in was refused. Try again.",
    "group": "You are signed in at the provider, but not a member of the group this page asks for.",
    "key": (
        "The provider signs with the client secret. Select a signing key in the provider's "
        "settings, so its tokens can be checked."
    ),
}


@dataclass(frozen=True)
class SignInSettings:
    issuer: str
    client_id: str
    client_secret: str
    # The page's address as the browser knows it; the way back and the cookie follow it
    public_url: str
    session_hours: int = 12
    group: str | None = None

    @property
    def redirect_uri(self) -> str:
        return self.public_url.rstrip("/") + CALLBACK_PATH

    @property
    def https(self) -> bool:
        return self.public_url.startswith("https://")


def build_client(
    settings: SignInSettings, client_kwargs: dict[str, Any] | None = None
) -> StarletteOAuth2App:
    """The Authlib client; `client_kwargs` reach its HTTP client, which is how tests hand in
    a provider that lives in the test process."""
    oauth = OAuth()
    client: StarletteOAuth2App = oauth.register(
        "provider",
        client_id=settings.client_id,
        client_secret=settings.client_secret,
        # Authlib refuses a discovery document that names another issuer than this one
        issuer=settings.issuer,
        server_metadata_url=settings.issuer.rstrip("/") + "/.well-known/openid-configuration",
        client_kwargs={
            "scope": "openid profile email",
            "code_challenge_method": "S256",
            "timeout": 10,
            **(client_kwargs or {}),
        },
    )
    return client


def _refuse(problem: str, reason: str, user: str | None = None) -> RedirectResponse:
    logger.warning("Sign-in refused: via=provider user=%s reason=%s", user or "-", reason)
    return RedirectResponse(f"/login?problem={problem}", status_code=303)


def _settings(request: Request) -> tuple[SignInSettings, StarletteOAuth2App]:
    settings: SignInSettings | None = request.app.state.sign_in
    if settings is None:
        raise HTTPException(404, "no sign-in provider is set")
    client: StarletteOAuth2App = request.app.state.oidc_client
    return settings, client


@router.get("/login/oidc")
async def start(request: Request) -> RedirectResponse:
    """Send the browser to the provider."""
    settings, client = _settings(request)
    try:
        metadata = await client.load_server_metadata()
        algorithms = metadata.get("id_token_signing_alg_values_supported") or []
        # Only when there is nothing else: a provider may offer it beside its real keys, and
        # Authlib takes a token from those keys alone
        if algorithms and all(a.startswith("HS") for a in algorithms):
            return _refuse("key", "the provider signs ID tokens with the client secret (HS256)")
        redirect: RedirectResponse = await client.authorize_redirect(request, settings.redirect_uri)
    except OAuthError as exc:
        return _refuse("provider", f"{exc.error}: {exc.description}")
    except Exception as exc:  # the provider is down, or answers with something else
        return _refuse("provider", f"{type(exc).__name__}: {exc}")
    return redirect


@router.get(CALLBACK_PATH)
async def callback(request: Request) -> RedirectResponse:
    """The way back from the provider: trade the code, let Authlib check the ID token."""
    settings, client = _settings(request)
    try:
        token = await client.authorize_access_token(request)
    except OAuthError as exc:
        # A token signed with the client secret, by a provider that has real keys as well
        problem = "key" if exc.error == "invalid_key_type" else "refused"
        return _refuse(problem, f"{exc.error}: {exc.description}")
    except Exception as exc:  # the token or key request failed
        return _refuse("provider", f"{type(exc).__name__}: {exc}")
    claims = token.get("userinfo")
    if not claims or not claims.get("sub"):
        # Authlib validates an ID token only when there is one; without it nobody is known
        return _refuse("refused", "the provider's answer holds no ID token")
    name = str(
        claims.get("preferred_username")
        or claims.get("name")
        or claims.get("email")
        or claims["sub"]
    )
    groups = claims.get("groups") or []
    if isinstance(groups, str):
        # One name and not a list: `in` on a text would also find a part of another name
        groups = [groups]
    if settings.group is not None and settings.group not in groups:
        return _refuse("group", f"not a member of group {settings.group}", name)
    now: float = request.app.state.now()
    request.session.clear()
    request.session["user"] = {
        "name": name,
        "sub": str(claims["sub"]),
        "exp": int(now) + settings.session_hours * 3600,
    }
    logger.info("Sign-in: user=%s via=provider", name)
    return RedirectResponse("/", status_code=303)
