"""Build the FastAPI application around a `Services` bundle."""

import asyncio
import secrets
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from remotebackups.config import ConfigError
from remotebackups.web import api, auth, health, oidc, pages, settings
from remotebackups.web.auth import SIGN_IN_COOKIE, AccessGuard
from remotebackups.web.oidc import SignInSettings, build_client
from remotebackups.web.services import Services

STATIC_DIR = Path(__file__).parent / "static"
TEMPLATES_DIR = Path(__file__).parent / "templates"
# The start of every message about a broken config.yaml; the page keys its banner on it
CONFIG_INVALID = "configuration is invalid: "


def create_app(
    services: Services,
    *,
    sse_poll_seconds: float = 0.5,
    web_token: str | None = None,
    read_token: str | None = None,
    sign_in: SignInSettings | None = None,
    session_secret: str | None = None,
    oidc_client_kwargs: dict[str, Any] | None = None,
    now: Callable[[], float] = time.time,
) -> FastAPI:
    app = FastAPI(
        title="remotebackups",
        version=services.version,
        docs_url="/docs",
        redoc_url=None,
    )
    app.state.services = services
    app.state.web_token = web_token
    app.state.sign_in = sign_in
    app.state.now = now
    app.state.settings_lock = asyncio.Lock()
    if web_token is not None or sign_in is not None:
        app.add_middleware(
            AccessGuard,
            token=web_token,
            read_token=read_token,
            sign_in=sign_in is not None,
            now=now,
        )
    if sign_in is not None:
        app.state.oidc_client = build_client(sign_in, oidc_client_kwargs)
        # Added after the guard, so it wraps it: the guard reads the session this one loads.
        # Without a secret the key is new at every start, and a restart signs everyone out
        app.add_middleware(
            SessionMiddleware,
            secret_key=session_secret or secrets.token_urlsafe(48),
            session_cookie=SIGN_IN_COOKIE,
            max_age=sign_in.session_hours * 3600,
            same_site="lax",
            https_only=sign_in.https,
        )
    app.add_exception_handler(ConfigError, config_invalid)
    app.state.sse_poll_seconds = sse_poll_seconds
    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(oidc.router)
    app.include_router(api.router)
    app.include_router(settings.router)
    app.include_router(pages.router)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    return app


async def config_invalid(request: Request, exc: Exception) -> JSONResponse:
    """config.yaml was edited into an invalid state while the service runs: say what is wrong.

    503 rather than a bare 500, and the same message the log and a manual run give, so the
    page can show it; the service itself keeps running and picks the file up once it is fixed.
    """
    problems = exc.problems if isinstance(exc, ConfigError) else [str(exc)]
    return JSONResponse({"detail": CONFIG_INVALID + "; ".join(problems)}, status_code=503)
