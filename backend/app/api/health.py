"""Liveness (``/health``) and readiness (``/ready``) endpoints.

Liveness says only that the process is up. Readiness says whether the dependencies the deployment
registered can be used right now. Both reveal no configuration, host, credential or error text:
readiness lists each check's NAME and whether it passed, nothing else."""

from collections.abc import Callable, Mapping
from typing import Literal

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel

from app import __version__

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: Literal["ok"]
    service: str
    version: str


class ReadinessResponse(BaseModel):
    status: Literal["ready", "not_ready"]
    checks: dict[str, bool]


@router.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    """Report that the API process is up.

    Deliberately reveals no configuration or environment details.
    """
    return HealthResponse(status="ok", service="nexoro-api", version=__version__)


@router.get("/ready", response_model=ReadinessResponse)
def ready(request: Request, response: Response) -> ReadinessResponse:
    """200 only when at least one check is registered and every one passes; otherwise 503. An
    application with no registered checks is never ready: readiness is opt-in by the composition
    root, so a bare app cannot claim it can serve."""
    checks: Mapping[str, Callable[[], None]] = getattr(request.app.state, "readiness", {}) or {}
    results: dict[str, bool] = {}
    for name, check in checks.items():
        try:
            check()
            results[name] = True
        except Exception:  # never surface the reason: it may name hosts or credentials
            results[name] = False
    is_ready = bool(results) and all(results.values())
    if not is_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadinessResponse(status="ready" if is_ready else "not_ready", checks=results)
