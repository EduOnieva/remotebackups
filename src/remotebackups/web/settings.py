"""The settings as the page edits them: `GET` and `PUT /api/settings`.

Only there when WEB_EDIT_CONFIG is on, and only for a person: one signed in through the
provider, or one who holds WEB_TOKEN; WEB_EDIT_WITHOUT_LOGIN lifts that. The read-only token
never gets here; the guard in web/auth.py stops it at its two paths. The checking and the
writing are in config/editor.py.
"""

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from remotebackups.config import ConfigError
from remotebackups.config.editor import SettingsConflictError, SettingsState
from remotebackups.web.api import mutating, services
from remotebackups.web.services import SettingsLike

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api")

MAY_EDIT = ("provider", "token")


class SettingsResponse(BaseModel):
    base: str
    values: dict[str, Any]
    environment: dict[str, Any]

    @classmethod
    def of(cls, state: SettingsState) -> "SettingsResponse":
        return cls(base=state.base, values=state.values, environment=state.environment)


class SettingsSave(BaseModel):
    # The fingerprint the form was loaded with: a save over a file that changed is refused
    base: str
    values: dict[str, Any]


def _editor(request: Request) -> tuple[SettingsLike, str, str]:
    """The editor and who asks; 404 when the switch is off, 403 for anyone but a person."""
    svc = services(request)
    editor = svc.settings
    if editor is None:
        raise HTTPException(
            404, "the settings are not edited from the page: WEB_EDIT_CONFIG is off"
        )
    who = getattr(request.state, "signed_in", None)
    if who is None and svc.edit_without_login:
        return editor, "-", "no login"
    if who is None or who.via not in MAY_EDIT:
        raise HTTPException(403, "only a person who is signed in may see or change the settings")
    return editor, who.name or "-", who.via


@router.get("/settings", response_model=SettingsResponse)
async def read_settings(request: Request) -> SettingsResponse:
    """What config.yaml holds, with defaults filled in, and the environment's side to show."""
    editor, _, _ = _editor(request)
    return SettingsResponse.of(await asyncio.to_thread(editor.read))


@router.put("/settings", response_model=SettingsResponse, dependencies=mutating)
async def save_settings(request: Request, body: SettingsSave) -> SettingsResponse | JSONResponse:
    """Write the settings as the new config.yaml.

    409 when the file changed since the form was loaded, 422 with the same problem lines as
    at start when the result would be refused, 500 with the reason when the file cannot be
    written; in all three cases config.yaml is as it was. A run that is going keeps the
    settings it started with: a save counts from the next run.
    """
    editor, user, via = _editor(request)
    try:
        # One save at a time: the check and the write belong together
        async with request.app.state.settings_lock:
            state, changed = await asyncio.to_thread(editor.save, body.base, body.values)
    except SettingsConflictError as exc:
        logger.warning("Settings not saved: user=%s via=%s reason=the file changed", user, via)
        raise HTTPException(409, str(exc)) from exc
    except ConfigError as exc:
        logger.warning(
            "Settings not saved: user=%s via=%s problems=%d", user, via, len(exc.problems)
        )
        return JSONResponse(
            {
                "detail": "the settings were not saved: " + "; ".join(exc.problems),
                "problems": exc.problems,
            },
            status_code=422,
        )
    except OSError as exc:
        # The folder is not root's, or the disk is full: say it, instead of a bare 500
        reason = (exc.strerror or str(exc)) + (f": {exc.filename}" if exc.filename else "")
        logger.error("Settings not saved: user=%s via=%s reason=%s", user, via, reason)
        advice = (
            "; the folder mounted at /config must belong to root"
            if isinstance(exc, PermissionError)
            else ""
        )
        raise HTTPException(500, f"config.yaml was not written: {reason}{advice}") from exc
    # Names of what changed, never a value
    logger.info(
        "Settings saved: user=%s via=%s changed=%s", user, via, ", ".join(changed) or "nothing"
    )
    return SettingsResponse.of(state)
