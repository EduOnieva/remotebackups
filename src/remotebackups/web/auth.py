"""Who may use the page and the API: three ways in, all optional.

- `WEB_TOKEN`: scripts send `Authorization: Bearer <token>`; the page asks once and keeps a
  cookie with a keyed hash of the token, because the live log (EventSource) and the log
  download (a link) cannot send a header.
- The sign-in with an OpenID Connect provider (web/oidc.py), which leaves a signed session.
- `WEB_READ_TOKEN`, for a dashboard card: a Bearer token that reads the status and nothing else.

/healthz stays open for Docker's own check, and the static files and the login routes for
the login itself. With none of the three set there is no guard at all.
"""

import hashlib
import hmac
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel
from starlette.types import ASGIApp, Receive, Scope, Send

from remotebackups.web.api import same_origin_json
from remotebackups.web.oidc import CALLBACK_PATH, PROBLEMS
from remotebackups.web.pages import templates

logger = logging.getLogger(__name__)

SESSION_COOKIE = "remotebackups_session"
# The signed session of a sign-in at the provider; Starlette's SessionMiddleware owns it
SIGN_IN_COOKIE = "remotebackups_signin"
OPEN_PATHS = ("/healthz", "/login", "/login/oidc", CALLBACK_PATH)
OPEN_PREFIXES = ("/static/",)
# All a dashboard card needs; the logs and the configuration name files and folders
READ_PATHS = ("/api/status", "/api/pool_status")
READ_METHODS = ("GET", "HEAD")

router = APIRouter()


@dataclass(frozen=True)
class SignedIn:
    """Who a request comes from: a person's name from the provider, else only the way in."""

    name: str | None
    via: str  # provider | token | read token


def session_value(token: str) -> str:
    return hmac.new(
        token.encode("utf-8"), b"remotebackups page session", hashlib.sha256
    ).hexdigest()


def _same(given: str, expected: str) -> bool:
    return hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8"))


class AccessGuard:
    """Lets a request through when it carries one of the ways in, and notes which."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        token: str | None,
        read_token: str | None,
        sign_in: bool,
        now: Callable[[], float] = time.time,
    ) -> None:
        self._app = app
        self._token = token
        self._session = session_value(token) if token is not None else None
        self._read_token = read_token
        self._sign_in = sign_in
        self._now = now
        # A token has no sign-in moment: its first use since the start is logged instead
        self._seen: set[str] = set()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self._open(scope["path"]):
            await self._app(scope, receive, send)
            return
        request = Request(scope)
        answer = self._who(request)
        if isinstance(answer, SignedIn):
            scope.setdefault("state", {})["signed_in"] = answer
            await self._app(scope, receive, send)
            return
        await answer(scope, receive, send)

    @staticmethod
    def _open(path: str) -> bool:
        return path in OPEN_PATHS or path.startswith(OPEN_PREFIXES)

    def _who(self, request: Request) -> SignedIn | Response:
        scheme, _, given = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer":
            return self._bearer(request, given.strip())
        if self._session is not None and _same(
            request.cookies.get(SESSION_COOKIE, ""), self._session
        ):
            return SignedIn(None, "token")
        user = request.scope.get("session", {}).get("user")
        if self._sign_in and isinstance(user, dict) and user.get("exp", 0) > self._now():
            return SignedIn(str(user.get("name")), "provider")
        if request.url.path == "/":
            # A person: straight to the provider when there is one, else to the token's page
            return RedirectResponse("/login/oidc" if self._sign_in else "/login", status_code=303)
        return self._login_required()

    def _bearer(self, request: Request, given: str) -> SignedIn | Response:
        if self._token is not None and _same(given, self._token):
            self._first_use("token")
            return SignedIn(None, "token")
        if self._read_token is not None and _same(given, self._read_token):
            path = request.url.path
            if request.method in READ_METHODS and path in READ_PATHS:
                self._first_use("read token")
                return SignedIn(None, "read token")
            logger.warning(
                "Refused: via=read token request=%s %s; it only reads the status",
                request.method,
                path,
            )
            return JSONResponse(
                {"detail": "the read-only token only opens GET " + " and ".join(READ_PATHS)},
                status_code=403,
            )
        logger.warning(
            "Refused: a wrong token as Bearer: request=%s %s", request.method, request.url.path
        )
        return self._login_required()

    def _first_use(self, via: str) -> None:
        if via not in self._seen:
            self._seen.add(via)
            logger.info("In use since this start: via=%s", via)

    @staticmethod
    def _login_required() -> Response:
        return JSONResponse(
            {"detail": "login required: sign in on the page, or send a token as a Bearer token"},
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )


class LoginRequest(BaseModel):
    token: str


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, problem: str | None = None) -> HTMLResponse:
    """The button for the provider and the token field, whichever are set.

    A visitor is sent straight to the provider, so this page is where one lands after a
    sign-out or a failed sign-in, and the way in with the token when the provider is down.
    """
    state = request.app.state
    if state.web_token is None and state.sign_in is None:
        raise HTTPException(404, "neither WEB_TOKEN nor a sign-in is set; the page needs no login")
    return templates.TemplateResponse(
        request,
        "login.html",
        {
            "token": state.web_token is not None,
            "sign_in": state.sign_in is not None,
            "problem": PROBLEMS.get(problem or ""),
        },
    )


@router.post(
    "/login", status_code=204, response_class=Response, dependencies=[Depends(same_origin_json)]
)
async def login(request: Request, body: LoginRequest) -> Response:
    """Trade the token for a cookie that lasts as long as the browser session."""
    token: str | None = request.app.state.web_token
    if token is None:
        raise HTTPException(404, "no WEB_TOKEN is set")
    if not _same(body.token, token):
        logger.warning("Sign-in refused: via=token reason=wrong token")
        raise HTTPException(401, "wrong token")
    logger.info("Sign-in: via=token")
    response = Response(status_code=204)
    forwarded = request.headers.get("x-forwarded-proto", request.url.scheme)
    response.set_cookie(
        SESSION_COOKIE,
        session_value(token),
        httponly=True,
        samesite="strict",
        secure=forwarded == "https",
    )
    return response


@router.post(
    "/logout", status_code=204, response_class=Response, dependencies=[Depends(same_origin_json)]
)
async def logout(request: Request) -> Response:
    """End this browser's login here; the provider's own session is not touched."""
    who: SignedIn | None = getattr(request.state, "signed_in", None)
    if "session" in request.scope:
        request.session.clear()
    logger.info(
        "Sign-out: user=%s via=%s", (who.name if who else None) or "-", who.via if who else "-"
    )
    response = Response(status_code=204)
    response.delete_cookie(SESSION_COOKIE)
    return response
