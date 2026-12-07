"""The optional WEB_TOKEN: a lock on the page and the API for a UI that has no accounts.

Scripts send `Authorization: Bearer <token>`. The page asks once and keeps a session cookie,
because the live log (EventSource) and the log download (a link) cannot send a header. The
cookie holds a keyed hash of the token, not the token. /healthz stays open for Docker's own
check, and the static files and the login page for the login itself.
"""

import hashlib
import hmac

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel
from starlette.types import ASGIApp, Receive, Scope, Send

from remotebackups.web.api import same_origin_json

SESSION_COOKIE = "remotebackups_session"
OPEN_PATHS = ("/healthz", "/login")
OPEN_PREFIXES = ("/static/",)

router = APIRouter()


def session_value(token: str) -> str:
    return hmac.new(
        token.encode("utf-8"), b"remotebackups page session", hashlib.sha256
    ).hexdigest()


def _same(given: str, expected: str) -> bool:
    return hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8"))


class TokenGuard:
    """Lets a request through when it carries the token or the session cookie."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self._app = app
        self._token = token
        self._session = session_value(token)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self._open(scope["path"]) or self._allowed(scope):
            await self._app(scope, receive, send)
            return
        response: Response
        if scope["path"] == "/":
            response = RedirectResponse("/login", status_code=303)
        else:
            response = JSONResponse(
                {"detail": "login required: send the WEB_TOKEN as a Bearer token"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        await response(scope, receive, send)

    @staticmethod
    def _open(path: str) -> bool:
        return path in OPEN_PATHS or path.startswith(OPEN_PREFIXES)

    def _allowed(self, scope: Scope) -> bool:
        request = Request(scope)
        scheme, _, given = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer" and _same(given.strip(), self._token):
            return True
        return _same(request.cookies.get(SESSION_COOKIE, ""), self._session)


class LoginRequest(BaseModel):
    token: str


@router.get("/login", response_class=FileResponse)
async def login_page(request: Request) -> FileResponse:
    if request.app.state.web_token is None:
        raise HTTPException(404, "no WEB_TOKEN is set; the page needs no login")
    return FileResponse(request.app.state.login_page, media_type="text/html")


@router.post(
    "/login", status_code=204, response_class=Response, dependencies=[Depends(same_origin_json)]
)
async def login(request: Request, body: LoginRequest) -> Response:
    """Trade the token for a cookie that lasts as long as the browser session."""
    token: str | None = request.app.state.web_token
    if token is None:
        raise HTTPException(404, "no WEB_TOKEN is set; the page needs no login")
    if not _same(body.token, token):
        raise HTTPException(401, "wrong token")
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
