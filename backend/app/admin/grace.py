"""The end of a client's grace period, as ``nexoro_app`` under that client's own signed context
(S8-T01, migration ``pl2_0001``): the worker acts on it, and an owner sees when it ends."""

import logging
import time
from collections.abc import Callable
from datetime import datetime
from uuid import UUID

from sqlalchemy.engine import Engine

from app.core.security.contracts import TenantPrincipal
from app.db.tenant_context import TenantContextSigner
from app.db.tenant_tx import run_in_tenant_transaction

logger = logging.getLogger("nexoro.worker")
EVERY_SECONDS = 300.0
_END = "SELECT nexoro_admin.end_grace()"
_STATE = "SELECT state, grace_until FROM nexoro.subscriptions WHERE tenant_id = %s"


class PostgresGrace:
    def __init__(self, engine: Engine, signer: TenantContextSigner) -> None:
        self._engine, self._signer = engine, signer

    def end(self, principal: TenantPrincipal) -> bool:
        """Close the client if its grace has ended. The database decides; True when it did."""
        return bool(
            run_in_tenant_transaction(
                self._engine,
                self._signer,
                principal,
                lambda c: c.exec_driver_sql(_END).scalar_one(),
            )
        )

    def state(self, principal: TenantPrincipal) -> tuple[str, datetime | None] | None:
        """The client's own subscription state and the end of its grace; None without one."""
        row = run_in_tenant_transaction(
            self._engine,
            self._signer,
            principal,
            lambda c: c.exec_driver_sql(_STATE, (principal.tenant.tenant_id,)).first(),
        )
        return None if row is None else (row[0], row[1])


def on_visits(
    end: Callable[[TenantPrincipal], bool], clock: Callable[[], float] = time.monotonic
) -> Callable[[TenantPrincipal], None]:
    """``end`` at most every five minutes for each client the worker visits. It never raises: the
    client's work goes on, and a later visit tries again."""
    due: dict[UUID, float] = {}

    def look(principal: TenantPrincipal) -> None:
        tenant = principal.tenant.tenant_id
        if clock() < due.get(tenant, float("-inf")):
            return
        due[tenant] = clock() + EVERY_SECONDS
        try:
            if end(principal):
                logger.warning("a client's grace period ended: its workspace is suspended")
        except Exception:
            logger.warning("the grace period could not be checked (details withheld)")

    return look
