"""`/healthz` for the Docker HEALTHCHECK: 200 while the service does its job.

Two things make it 503: the scheduler loop is dead, or the copies have stopped, which is a
scheduled run that did not end well in time (scheduler.py has the rule). A destination that
does not answer right now is not one of them: a sleeping NAS is normal.
"""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from remotebackups.web.schemas import HealthResponse
from remotebackups.web.services import Services

router = APIRouter()


@router.get("/healthz", response_model=HealthResponse)
async def healthz(request: Request) -> JSONResponse:
    svc: Services = request.app.state.services
    reasons = []
    if not svc.scheduler_alive():
        reasons.append("scheduler is not running")
    stopped = svc.copies_stopped()
    if stopped is not None:
        reasons.append(stopped)
    # An unreachable remote is shown in the UI, not reported here: a sleeping NAS is normal
    body = HealthResponse(
        status="ok" if not reasons else "degraded",
        version=svc.version,
        reasons=reasons,
        next_run_at=svc.next_run_at(),
    )
    return JSONResponse(body.model_dump(mode="json"), status_code=200 if not reasons else 503)
