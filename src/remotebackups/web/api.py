"""The JSON API under /api."""

import logging
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import PlainTextResponse, StreamingResponse

from remotebackups.config import Config, ConfigError, FolderConfig
from remotebackups.notify import NotifyError
from remotebackups.sync import (
    DeleteNotAllowedError,
    RunAlreadyActiveError,
    RunOptions,
    RunOutcome,
    RunState,
    RunTrigger,
    UnknownFolderError,
)
from remotebackups.truenas.service import TrueNASDetails
from remotebackups.web.schemas import (
    FolderInfo,
    FolderUpdate,
    RemoteInfo,
    RunAccepted,
    RunDetail,
    RunRequest,
    RunSummary,
    ScheduleInfo,
    ScheduleUpdate,
    SignedInInfo,
    StatusResponse,
)
from remotebackups.web.services import RemoteStatusLike, Services
from remotebackups.web.sse import stream_run_log

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api")

MAX_LOG_CHUNK = 1024 * 1024
RUN_ID = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{4}")


def services(request: Request) -> Services:
    result: Services = request.app.state.services
    return result


def same_origin_json(request: Request) -> None:
    """Refuse what an HTML form on another site can send: the CSRF guard of a UI without login.

    A form cannot set a JSON content type, and browsers mark cross-site requests with
    Sec-Fetch-Site, or at least with an Origin that is not ours (older Safari sends only the
    latter). Scripts and curl add the header; the page's own fetch already does.
    """
    if request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
        raise HTTPException(403, "cross-site request refused")
    origin = request.headers.get("origin")
    if origin is not None:
        # Behind a reverse proxy the browser's host arrives in X-Forwarded-Host
        ours = {request.headers.get("host"), request.headers.get("x-forwarded-host")}
        if urlsplit(origin).netloc not in ours:
            raise HTTPException(403, "cross-site request refused")
    media_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if media_type != "application/json":
        raise HTTPException(403, "state changes need Content-Type: application/json")


mutating = [Depends(same_origin_json)]


def valid_run_id(run_id: str) -> str:
    """Ids come from `new_run_id`; anything else is not a run, whatever the filesystem holds."""
    if not RUN_ID.fullmatch(run_id):
        raise HTTPException(404, f"run {run_id} not found")
    return run_id


RunId = Annotated[str, Depends(valid_run_id)]


def _remote_info(svc: Services, remote: RemoteStatusLike) -> RemoteInfo:
    config = svc.config_provider()
    return RemoteInfo(
        host=config.remote.host,
        user=config.remote.user,
        port=config.remote.port,
        auth="password" if config.remote.password else "key",
        host_key_policy=config.remote.host_key_policy.value,
        ok=remote.ok,
        message=remote.message,
        checked_at=remote.checked_at,
    )


@router.get("/status", response_model=StatusResponse)
async def status(request: Request) -> StatusResponse:
    svc = services(request)
    config = svc.config_provider()
    current = svc.engine.current
    # Set by the guard in web/auth.py; absent when no login is set up
    who = getattr(request.state, "signed_in", None)
    return StatusResponse(
        state=svc.engine.state,
        current_run=RunSummary.from_record(current) if current else None,
        last_run=_last_finished(svc),
        next_run_at=svc.next_run_at(),
        schedule=config.schedule.cron,
        schedule_paused=svc.pauses.schedule(),
        remote=_remote_info(svc, svc.remote_status()),
        truenas_enabled=svc.truenas.enabled,
        notify=config.notify.url is not None,
        allow_delete=config.allow_delete,
        edit_config=svc.settings is not None,
        dark_theme=config.ui.dark_theme,
        locale=config.ui.locale,
        clock=config.ui.clock,
        version=svc.version,
        started_at=svc.started_at,
        signed_in=SignedInInfo(name=who.name, via=who.via) if who is not None else None,
    )


@router.post("/remote/check", response_model=RemoteInfo, dependencies=mutating)
async def check_remote(request: Request) -> RemoteInfo:
    """Probe the SSH login now instead of waiting for the periodic check.

    Not during a run: a key limited by rrsync refuses the check while a transfer holds its
    lock, and the answer would be a wrong "no".
    """
    svc = services(request)
    if svc.engine.current is not None:
        raise HTTPException(
            409,
            "no check while a run is going: the run itself shows whether the destination answers",
        )
    return _remote_info(svc, await svc.probe_remote())


@router.post("/notify/test", status_code=204, response_class=Response, dependencies=mutating)
async def send_test_notification(request: Request) -> Response:
    """Send a test message to the webhook now; 502 with the reason when it does not arrive."""
    try:
        await services(request).send_test_notification()
    except NotifyError as exc:
        status = 400 if services(request).config_provider().notify.url is None else 502
        raise HTTPException(status, str(exc)) from exc
    return Response(status_code=204)


@router.get("/folders", response_model=list[FolderInfo])
async def folders(request: Request) -> list[FolderInfo]:
    svc = services(request)
    paused = svc.pauses.folders()
    config = svc.config_provider()
    return [_folder_info(f, paused, config) for f in config.folders]


@router.put("/folders/{name}", response_model=FolderInfo, dependencies=mutating)
async def update_folder(request: Request, name: str, body: FolderUpdate) -> FolderInfo:
    """Pause a folder until the container restarts, or resume it.

    Refused during a run: the run already has its folder list, and a toggle that only
    applies next time would look like it did nothing.
    """
    svc = services(request)
    if svc.engine.current is not None:
        raise HTTPException(409, "cannot pause or resume folders while a run is active")
    config = svc.config_provider()
    folder = next((f for f in config.folders if f.name == name), None)
    if folder is None:
        raise HTTPException(404, f"folder {name} not found")
    if not folder.enabled:
        raise HTTPException(400, f"folder {name} is disabled in config.yaml; edit the file")
    paused = svc.pauses.set_folder(name, paused=body.paused).folders
    logger.info(
        "Folder %s from the UI: folder_name=%s", "paused" if body.paused else "resumed", name
    )
    return _folder_info(folder, paused, config)


@router.put("/schedule", response_model=ScheduleInfo, dependencies=mutating)
async def update_schedule(request: Request, body: ScheduleUpdate) -> ScheduleInfo:
    """Pause scheduled runs until the container restarts, or resume them.

    Due runs are skipped while paused, never deferred, so resuming starts nothing by itself.
    Manual runs are not affected.
    """
    svc = services(request)
    cron = svc.config_provider().schedule.cron
    if cron is None:
        raise HTTPException(400, "there is no schedule to pause; schedule.cron is not set")
    state = svc.pauses.set_schedule(paused=body.paused)
    logger.info("Schedule %s from the UI", "paused" if body.paused else "resumed")
    return ScheduleInfo(cron=cron, paused=state.schedule, next_run_at=svc.next_run_at())


def _folder_info(folder: FolderConfig, paused: frozenset[str], config: Config) -> FolderInfo:
    ownership = folder.ownership or config.rsync.ownership
    return FolderInfo(
        name=folder.name,
        source=folder.source,
        destination=folder.destination,
        enabled=folder.enabled,
        paused=folder.name in paused,
        # What holds for this folder in the end: its own switch under the instance's lock
        allow_delete=folder.allow_delete and config.allow_delete,
        mirror=folder.mirror,
        source_exists=_exists(folder.source),
        ownership=ownership.value,
        ownership_differs=ownership is not config.rsync.ownership,
    )


@router.post("/runs", response_model=RunAccepted, status_code=202, dependencies=mutating)
async def start_run(request: Request, body: RunRequest | None = None) -> RunAccepted:
    svc = services(request)
    body = body or RunRequest()
    try:
        record = await svc.engine.start(
            RunTrigger.MANUAL,
            RunOptions(delete=body.delete, dry_run=body.dry_run, folders=body.folders),
        )
    except RunAlreadyActiveError as exc:
        raise HTTPException(409, f"run {exc.run_id} is already active") from exc
    except (UnknownFolderError, DeleteNotAllowedError) as exc:
        raise HTTPException(400, str(exc)) from exc
    except ConfigError as exc:
        raise HTTPException(400, "configuration is invalid: " + "; ".join(exc.problems)) from exc
    logger.info(
        "Manual run %s started from the UI: delete=%s dry_run=%s folders=%s",
        record.id,
        body.delete,
        body.dry_run,
        ", ".join(body.folders) if body.folders else "all",
    )
    return RunAccepted(run_id=record.id, state=RunState.RUNNING)


@router.post(
    "/runs/current/cancel", response_model=RunAccepted, status_code=202, dependencies=mutating
)
async def cancel_run(request: Request) -> RunAccepted:
    svc = services(request)
    current = svc.engine.current
    if current is None:
        raise HTTPException(404, "no run is active")
    await svc.engine.cancel("user")
    return RunAccepted(run_id=current.id, state=RunState.CANCELLING)


@router.get("/runs", response_model=list[RunSummary])
async def list_runs(
    request: Request,
    response: Response,
    limit: Annotated[int, Query(ge=1, le=500)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[RunSummary]:
    """Run summaries, newest first. `offset` skips the newest ones, and `X-Total-Count` says
    how many there are in all, so a caller can page; the answer itself stays a plain list."""
    history = services(request).history
    response.headers["X-Total-Count"] = str(history.count())
    return [RunSummary.from_record(r) for r in history.list_runs(limit, offset)]


@router.delete("/runs", status_code=204, response_class=Response, dependencies=mutating)
async def clear_runs(request: Request) -> Response:
    svc = services(request)
    if svc.engine.current is not None:
        raise HTTPException(409, "cannot clear history while a run is active")
    svc.history.clear()
    return Response(status_code=204)


@router.get("/runs/{run_id}", response_model=RunDetail)
async def get_run(request: Request, run_id: RunId) -> RunDetail:
    record = services(request).history.get(run_id)
    if record is None:
        raise HTTPException(404, f"run {run_id} not found")
    return RunDetail.from_record(record)


@router.get("/runs/{run_id}/log", response_class=PlainTextResponse)
async def get_run_log(
    request: Request,
    run_id: RunId,
    offset: Annotated[int, Query(ge=0)] = 0,
    max_bytes: Annotated[int, Query(ge=1, le=MAX_LOG_CHUNK)] = 65536,
    tail: Annotated[int | None, Query(ge=1, le=MAX_LOG_CHUNK)] = None,
) -> PlainTextResponse:
    """A chunk of the log from `offset`, or with `tail` the last N bytes from a line boundary.

    `X-Log-Start` and `X-Log-Offset` are the byte range returned; `X-Log-Complete` says
    whether the run is over and the range reaches the end of the file.
    """
    svc = services(request)
    record = svc.history.get(run_id)
    if record is None:
        raise HTTPException(404, f"run {run_id} not found")
    path = svc.history.log_path(run_id)
    if tail is not None:
        start, chunk, size = _read_tail(path, tail)
    else:
        start = offset
        chunk, size = _read_chunk(path, offset, max_bytes)
    new_offset = start + len(chunk)
    complete = record.outcome is not RunOutcome.RUNNING and new_offset >= size
    return PlainTextResponse(
        chunk.decode("utf-8", "replace"),
        headers={
            "X-Log-Start": str(start),
            "X-Log-Offset": str(new_offset),
            "X-Log-Complete": str(complete).lower(),
        },
    )


@router.get("/runs/{run_id}/log/download")
async def download_run_log(request: Request, run_id: RunId) -> StreamingResponse:
    """The log file, however large, as a download; of a running log, what it holds by now."""
    svc = services(request)
    if svc.history.get(run_id) is None:
        raise HTTPException(404, f"run {run_id} not found")
    path = svc.history.log_path(run_id)
    if not path.exists():
        raise HTTPException(404, f"run {run_id} has no log")
    size = path.stat().st_size
    return StreamingResponse(
        _first_bytes(path, size),
        media_type="text/plain",
        headers={
            "Content-Length": str(size),
            "Content-Disposition": f'attachment; filename="{run_id}.log"',
        },
    )


@router.get("/runs/{run_id}/log/stream")
async def stream_log(
    request: Request, run_id: RunId, start: Annotated[int, Query(ge=0)] = 0
) -> StreamingResponse:
    """Lines from byte `start` on, then live. A reconnecting browser's `Last-Event-ID` wins.

    The page opens a running log from the end of what it fetched with `tail`; without
    `start`, a log of hundreds of thousands of lines would replay through the browser.
    """
    svc = services(request)
    if svc.history.get(run_id) is None:
        raise HTTPException(404, f"run {run_id} not found")
    last_event_id = request.headers.get("Last-Event-ID", "")
    if last_event_id.isdigit():
        start = int(last_event_id)
    poll = float(request.app.state.sse_poll_seconds)
    return StreamingResponse(
        stream_run_log(svc.history, run_id, start, poll_seconds=poll),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/config")
async def effective_config(request: Request) -> dict[str, Any]:
    """The effective configuration with secrets masked."""
    result: dict[str, Any] = services(request).config_provider().model_dump(mode="json")
    return result


@router.get("/truenas", response_model=TrueNASDetails)
async def truenas_details(request: Request) -> TrueNASDetails:
    """Pools with usage and health, and the current alerts, for the UI card."""
    return await services(request).truenas.details()


@router.get("/pool_status")
async def pool_status(request: Request) -> dict[str, int | str]:
    """Kept shape-compatible with v1: dashboards read `sync_errors`, `alerts` and pool keys."""
    svc = services(request)
    result: dict[str, int | str] = {"sync_errors": _not_copied(svc)}
    result.update(await svc.truenas.pool_status())
    return result


def _last_finished(svc: Services) -> RunSummary | None:
    record = svc.history.newest(lambda run: run.outcome is not RunOutcome.RUNNING)
    return RunSummary.from_record(record) if record is not None else None


def _not_copied(svc: Services) -> int:
    """How many folders the last real run should have copied and did not.

    A run that failed before its first folder, or was cut short, leaves its folders skipped
    and not failed; for a dashboard they are missing all the same.
    """
    last = svc.history.newest(lambda run: run.outcome is not RunOutcome.RUNNING and not run.dry_run)
    if last is None:
        return 0
    if last.outcome in (RunOutcome.FAILED, RunOutcome.ABORTED):
        return max(1, len(last.folders) - last.folders_ok - last.folders_warned)
    return last.folders_failed


def _exists(path: str) -> bool:
    return Path(path).is_dir()


def _first_bytes(path: Path, size: int) -> Iterator[bytes]:
    """The first `size` bytes of a file, piece by piece, and no more.

    A running log grows while it is sent. FileResponse reads to the end of the file, so it
    sends more than the length it has announced, and the server breaks the download off.
    """
    with path.open("rb") as handle:
        while size > 0 and (data := handle.read(min(size, MAX_LOG_CHUNK))):
            size -= len(data)
            yield data


def _read_chunk(path: Path, offset: int, max_bytes: int) -> tuple[bytes, int]:
    if not path.exists():
        return b"", 0
    size: int = path.stat().st_size
    with path.open("rb") as handle:
        handle.seek(offset)
        data: bytes = handle.read(max_bytes)
    return data, size


def _read_tail(path: Path, tail: int) -> tuple[int, bytes, int]:
    """The last `tail` bytes, moved forward to the next line start so no line is cut.

    A running log may end mid-line; that fragment is left out so the range ends at a line
    boundary and a stream opened at `X-Log-Offset` delivers the line whole.
    """
    if not path.exists():
        return 0, b"", 0
    size: int = path.stat().st_size
    start = max(0, size - tail)
    with path.open("rb") as handle:
        handle.seek(start)
        data: bytes = handle.read()
    if start > 0:
        newline = data.find(b"\n")
        if newline >= 0:
            start += newline + 1
            data = data[newline + 1 :]
    if data and not data.endswith(b"\n"):
        last = data.rfind(b"\n")
        if last >= 0:
            data = data[: last + 1]
    return start, data, size
