"""Liveness endpoint used by local tooling and the deployment platform."""

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel

from app import __version__

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: Literal["ok"]
    service: str
    version: str


@router.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    """Report that the API process is up.

    Deliberately reveals no configuration or environment details. Dependency checks
    (database, Redis) will be added as a separate readiness endpoint when those exist.
    """
    return HealthResponse(status="ok", service="nexoro-api", version=__version__)
