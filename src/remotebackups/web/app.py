"""Build the FastAPI application around a `Services` bundle."""

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from remotebackups.config import ConfigError
from remotebackups.web import api, auth, health, pages
from remotebackups.web.auth import TokenGuard
from remotebackups.web.services import Services

STATIC_DIR = Path(__file__).parent / "static"
TEMPLATES_DIR = Path(__file__).parent / "templates"
# The start of every message about a broken config.yaml; the page keys its banner on it
CONFIG_INVALID = "configuration is invalid: "


def create_app(
    services: Services, *, sse_poll_seconds: float = 0.5, web_token: str | None = None
) -> FastAPI:
    app = FastAPI(
        title="remotebackups",
        version=services.version,
        docs_url="/docs",
        redoc_url=None,
    )
    app.state.services = services
    app.state.web_token = web_token
    app.state.login_page = TEMPLATES_DIR / "login.html"
    if web_token is not None:
        app.add_middleware(TokenGuard, token=web_token)
    app.add_exception_handler(ConfigError, config_invalid)
    app.state.sse_poll_seconds = sse_poll_seconds
    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(api.router)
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
