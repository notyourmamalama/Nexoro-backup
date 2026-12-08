"""The clients to serve, read from the database (``dp1_0001``, S8-T07), not from the environment.

Each call asks ``nexoro_admin.dispatch_targets()`` under a context signed with the dispatcher's key
for the NIL workspace. Errors are not caught here: a database outage must not look like "no clients"
(the worker's last line logs it and the next poll retries; readiness reports not ready)."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy.engine import Engine

from app.db.tenant_context import DispatchDiscovery, TenantContextSigner
from app.db.tenant_tx import _SET_CONTEXT, _TXID
from app.execution.dispatcher import Target, TargetSource

NIL = UUID(int=0)
_LIST = "SELECT target_tenant, target_user FROM nexoro_admin.dispatch_targets()"


class DatabaseTargetSource(TargetSource):
    def __init__(self, engine: Engine, signer: TenantContextSigner) -> None:
        self._engine, self._signer = engine, signer

    def targets(self) -> Sequence[Target]:
        with self._engine.begin() as c:
            txid = c.exec_driver_sql(_TXID).scalar_one()
            token = self._signer.sign(NIL, NIL, int(txid), dispatch=DispatchDiscovery())
            c.exec_driver_sql(_SET_CONTEXT, (token,))
            return [Target(UUID(str(t)), UUID(str(u))) for t, u in c.exec_driver_sql(_LIST).all()]
