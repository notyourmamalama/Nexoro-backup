"""One short transaction as a verified (user, tenant), shared by the tenant-table repositories.

``txid_current()``, then ``set_config('app.ctx', <tenant context>, true)`` (signed for the verified
user and tenant, a bound parameter, transaction-local), then the caller's statements. Row-level
security does the isolation; see ``app.agents.postgres`` and DECISIONS S3b.

Fail closed. Domain errors the caller raises (conflict, not found) pass through unchanged. A driver
error whose SQLSTATE the caller named in ``known`` becomes that error (for example 23505, a unique
violation, becomes a conflict); every other driver error is a generic 503: never the driver's text.
"""

import logging
from collections.abc import Callable, Mapping

import psycopg
import sqlalchemy.exc
from sqlalchemy.engine import Connection, Engine

from app.core.security.contracts import TenantPrincipal
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.db.principal_context import SETTING_NAME
from app.db.tenant_context import MailboxMove, TenantContextSigner

logger = logging.getLogger("nexoro.db")

_TXID = "SELECT pg_catalog.txid_current()"
_SET_CONTEXT = f"SELECT pg_catalog.set_config('{SETTING_NAME}', %s, true)"
_INSUFFICIENT_PRIVILEGE = "42501"


def _sqlstate(error: BaseException) -> str | None:
    state = getattr(getattr(error, "orig", error), "sqlstate", None)
    return state if isinstance(state, str) else None


def run_in_tenant_transaction[T](
    engine: Engine,
    signer: TenantContextSigner,
    principal: TenantPrincipal,
    work: Callable[[Connection], T],
    known: Mapping[str, Callable[[], Exception]] | None = None,
    move: MailboxMove | None = None,
) -> T:
    try:
        with engine.begin() as connection:
            txid = connection.exec_driver_sql(_TXID).scalar_one()
            token = signer.sign(principal.user_id, principal.tenant.tenant_id, int(txid), move)
            connection.exec_driver_sql(_SET_CONTEXT, (token,))
            return work(connection)
    except (psycopg.Error, sqlalchemy.exc.SQLAlchemyError) as error:
        state = _sqlstate(error)
        if known is not None and state is not None and state in known:
            raise known[state]() from None
        reason = (
            InfrastructureReason.PRINCIPAL_REJECTED
            if state == _INSUFFICIENT_PRIVILEGE
            else InfrastructureReason.DATABASE
        )
        logger.warning("tenant query failed (%s)", reason.value)  # the category only
        raise InfrastructureUnavailableError(reason) from None
