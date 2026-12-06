"""A client's features and limits (S5-T09): set by staff (``ad11_0001``), enforced here inside
the transaction that makes the thing. No row means all on and no limit. Codes are fixed words."""

from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.engine import Connection

_READ = "SELECT mailboxes_enabled, max_agents FROM nexoro.tenant_entitlements WHERE tenant_id = %s"
_COUNT_AGENTS = "SELECT count(*) FROM nexoro.agents WHERE tenant_id = %s AND lifecycle = 'active'"
_LOCK = "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(%s, 0))"


class EntitlementError(Exception):
    """The client's plan does not allow this. Maps to 403 with a fixed code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


MAILBOXES_OFF = "mailboxes_not_enabled"
AGENT_LIMIT = "agent_limit_reached"


def require_mailboxes(c: Connection, tenant_id: UUID) -> None:
    row = c.exec_driver_sql(_READ, (tenant_id,)).first()
    if row is not None and not row[0]:
        raise EntitlementError(MAILBOXES_OFF)


def require_agent_room(c: Connection, tenant_id: UUID) -> None:
    """One more active agent must fit under ``max_agents``. One client's creations are serialised
    by a transaction lock, so two at once cannot both take the last place."""
    row = c.exec_driver_sql(_READ, (tenant_id,)).first()
    if row is None or row[1] is None:
        return
    c.exec_driver_sql(_LOCK, (f"agents:{tenant_id}",))
    if c.exec_driver_sql(_COUNT_AGENTS, (tenant_id,)).scalar_one() >= row[1]:
        raise EntitlementError(AGENT_LIMIT)


def _handle(request: Request, exc: Exception) -> JSONResponse:
    code = exc.code if isinstance(exc, EntitlementError) else "entitlement"
    return JSONResponse(
        status_code=403, content={"detail": code}, headers={"Cache-Control": "no-store"}
    )


def register_entitlement_handler(app: FastAPI) -> None:
    app.add_exception_handler(EntitlementError, _handle)
