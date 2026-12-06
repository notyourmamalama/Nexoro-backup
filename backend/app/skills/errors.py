"""Domain errors with one generic body each, like the frozen 401/403/404 bodies (never which rule
was hit): a request that clashes with current state (a duplicate, a disabled skill, an unverified
claim against a verified fact) is 409; a request naming something that is not there or not its
own (a summary pointing at messages of another conversation) is 422.
"""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

CONFLICT_DETAIL = "Conflict"


class ConflictError(Exception):
    """The request clashes with the current state. Maps to 409."""


class InvalidReferenceError(Exception):
    """The request refers to records that do not exist for the caller. Maps to 422."""


def _handle(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=409, content={"detail": CONFLICT_DETAIL}, headers={"Cache-Control": "no-store"}
    )


def _handle_invalid(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={"detail": "Invalid reference"},
        headers={"Cache-Control": "no-store"},
    )


class UpstreamError(Exception):
    """An external provider refused or failed a request we made. Maps to a generic 502."""


def _handle_upstream(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=502, content={"detail": "Upstream error"}, headers={"Cache-Control": "no-store"}
    )


class AccountError(Exception):
    """A reconnect whose provider account was not shown to be the connection's own. 409 with a
    fixed code, so the person can be told what to do; it only concerns a connection the caller may
    already reauthorise."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _handle_account(request: Request, exc: Exception) -> JSONResponse:
    code = exc.code if isinstance(exc, AccountError) else CONFLICT_DETAIL
    return JSONResponse(
        status_code=409, content={"detail": code}, headers={"Cache-Control": "no-store"}
    )


def register_domain_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ConflictError, _handle)
    app.add_exception_handler(InvalidReferenceError, _handle_invalid)
    app.add_exception_handler(UpstreamError, _handle_upstream)
    app.add_exception_handler(AccountError, _handle_account)
