"""Turns the three authorization exceptions into the frozen error responses, and infrastructure
failures (key source or database down) into one generic 503.

Bodies and headers come only from ``ERROR_RESPONSES`` (``docs/PHASE2_CONTRACT.md`` section 3), so
every route answers identically and a response never reveals which check failed. The internal
reason of an authentication failure goes to the server log as a category; the token never does.
"""

import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.core.security.contracts import ERROR_RESPONSES, AuthenticationError, ErrorResponse
from app.core.security.infrastructure import (
    DATABASE_OUTAGE_ERRORS,
    InfrastructureReason,
    InfrastructureUnavailableError,
)

logger = logging.getLogger("nexoro.auth")

NO_STORE = {"Cache-Control": "no-store"}


def _frozen_response(exc: Exception) -> ErrorResponse:
    for cls in type(exc).__mro__:
        found = ERROR_RESPONSES.get(cls)
        if found is not None:
            return found
    raise exc  # pragma: no cover - only registered exception types reach this handler


def _handle(request: Request, exc: Exception) -> JSONResponse:
    frozen = _frozen_response(exc)
    if isinstance(exc, AuthenticationError):
        logger.info("authentication failed (%s)", exc.category.value)
    return JSONResponse(
        status_code=frozen.status_code,
        content={"detail": frozen.detail},
        headers={**frozen.headers, **NO_STORE},
    )


# The 503 is NOT part of the frozen table (it adds a status, it does not change a frozen body):
# one generic answer for every infrastructure failure, with no detail about which part is down.
UNAVAILABLE_DETAIL = "Service unavailable"
RETRY_AFTER_SECONDS = "10"


def _handle_unavailable(request: Request, exc: Exception) -> JSONResponse:
    reason = (
        exc.reason
        if isinstance(exc, InfrastructureUnavailableError)
        else InfrastructureReason.DATABASE
    )
    # The category only: never the exception text, which a driver may fill with host names or SQL.
    logger.warning("service unavailable (%s)", reason.value)
    return JSONResponse(
        status_code=503,
        content={"detail": UNAVAILABLE_DETAIL},
        headers={"Retry-After": RETRY_AFTER_SECONDS, **NO_STORE},  # no WWW-Authenticate: not a 401
    )


def register_auth_error_handlers(app: FastAPI) -> None:
    """Register one handler per exception in the frozen table, plus the generic 503."""
    for exception_type in ERROR_RESPONSES:
        app.add_exception_handler(exception_type, _handle)
    outage_types: tuple[type[Exception], ...] = (
        InfrastructureUnavailableError,
        *DATABASE_OUTAGE_ERRORS,
    )
    for outage_type in outage_types:
        app.add_exception_handler(outage_type, _handle_unavailable)
