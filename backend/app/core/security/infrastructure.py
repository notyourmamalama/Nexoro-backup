"""Infrastructure failures: our side is broken, the caller's credentials are not (503, not 401).

``InfrastructureUnavailableError`` is raised when something Nexoro depends on cannot answer: the
signing-key source (JWKS) is unreachable or returns an unusable key set, or the user, membership or
database layer is down. It is deliberately NOT an ``AuthenticationError``: a 401 tells a client its
credentials are bad and makes it sign the user out, which is wrong during an outage.

The exception carries only a fixed ``reason`` category (for logs and operators). It never carries a
token, a key, a response body, a host name or the text of the underlying error: every raise site
uses ``from None`` so a traceback cannot leak them either.

``DATABASE_OUTAGE_ERRORS`` lists the driver exceptions that mean "the database is unreachable or
timed out". They get the same 503 as ``InfrastructureUnavailableError``. Integrity, syntax or
permission errors are NOT in the list: those are bugs (500), not outages.
"""

from enum import StrEnum

import psycopg
import sqlalchemy.exc


class InfrastructureReason(StrEnum):
    """Why the service is unavailable. Fixed values only, safe to log."""

    JWKS_UNREACHABLE = "jwks_unreachable"  # timeout, connection or TLS failure
    JWKS_BAD_RESPONSE = "jwks_bad_response"  # status, redirect, content type or size
    JWKS_INVALID = "jwks_invalid"  # not a valid key set
    JWKS_NO_USABLE_KEYS = "jwks_no_usable_keys"  # valid, but no key for an allowed algorithm
    DIRECTORY = "directory_unavailable"
    PRINCIPAL_REJECTED = "principal_context_rejected"  # the database refused our signed context
    DATABASE = "database_unavailable"
    CONNECTOR_NOT_CONFIGURED = "connector_not_configured"  # no credential key or OAuth app set


class InfrastructureUnavailableError(Exception):
    """A dependency of authentication or authorization is down. Maps to a generic 503."""

    def __init__(self, reason: InfrastructureReason) -> None:
        super().__init__("service unavailable")
        self.reason = reason


# Connection-level and timeout failures only.
DATABASE_OUTAGE_ERRORS: tuple[type[Exception], ...] = (
    psycopg.OperationalError,
    psycopg.InterfaceError,
    sqlalchemy.exc.OperationalError,
    sqlalchemy.exc.InterfaceError,
    sqlalchemy.exc.TimeoutError,
)
