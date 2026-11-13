"""Turns the three authorization exceptions into the frozen error responses.

Bodies and headers come only from ``ERROR_RESPONSES`` (``docs/PHASE2_CONTRACT.md`` section 3), so
every route answers identically and a response never reveals which check failed. The internal
reason of an authentication failure goes to the server log as a category; the token never does.
"""

import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.core.security.contracts import ERROR_RESPONSES, AuthenticationError, ErrorResponse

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


def register_auth_error_handlers(app: FastAPI) -> None:
    """Register one handler per exception in the frozen table."""
    for exception_type in ERROR_RESPONSES:
        app.add_exception_handler(exception_type, _handle)
