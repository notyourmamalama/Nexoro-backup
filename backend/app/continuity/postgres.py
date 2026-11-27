# ruff: noqa: S608, E501 - every interpolation is a module constant
"""PostgreSQL handover repository as ``nexoro_app`` (DECISIONS S3b, migration ``st1_0001``): one
short transaction per call under the signed tenant context, append-only."""

from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb
from sqlalchemy.engine import Connection, Engine

from app.continuity.models import Handover
from app.continuity.repository import NewHandover
from app.core.security.contracts import TenantPrincipal
from app.db.tenant_context import TenantContextSigner
from app.db.tenant_tx import run_in_tenant_transaction
from app.memory.postgres import Row, _build, _corrupt, _one, _rows

_COLUMNS = (
    "seq, tenant_id, task_id, attempt, agent_id, agent_version, source, state, created_by, created_at"
).split(", ")
HANDOVER = ", ".join(_COLUMNS)
_INSERT = (
    "INSERT INTO nexoro.task_handovers (tenant_id, task_id, attempt, agent_id, agent_version, "
    f"source, state, created_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING {HANDOVER}"
)
_LIST = (
    f"SELECT {HANDOVER} FROM nexoro.task_handovers WHERE tenant_id = %s AND task_id = %s "
    "ORDER BY seq DESC LIMIT %s"
)


def _handover(row: Row, tenant: UUID) -> Handover:
    return _build(Handover, _COLUMNS, row, tenant)


class PostgresHandoverRepository:
    def __init__(self, engine: Engine, signer: TenantContextSigner) -> None:
        self._engine = engine
        self._signer = signer

    def _run(self, principal: TenantPrincipal, work: Any) -> Any:
        return run_in_tenant_transaction(self._engine, self._signer, principal, work)

    def insert(self, principal: TenantPrincipal, new: NewHandover) -> Handover:
        tenant = principal.tenant.tenant_id
        params = (
            tenant, new.task_id, new.attempt, new.agent_id, new.agent_version, new.source,
            Jsonb(new.state.model_dump(mode="json")), principal.user_id,
        )  # fmt: skip

        def work(c: Connection) -> Handover:
            row = _one(_rows(c, _INSERT, params))
            if row is None:
                raise _corrupt()
            return _handover(row, tenant)

        stored: Handover = self._run(principal, work)
        return stored

    def latest(self, principal: TenantPrincipal, task_id: UUID) -> Handover | None:
        found = self.list(principal, task_id, 1)
        return found[0] if found else None

    def list(self, principal: TenantPrincipal, task_id: UUID, limit: int) -> list[Handover]:
        tenant = principal.tenant.tenant_id
        rows: list[Row] = self._run(principal, lambda c: _rows(c, _LIST, (tenant, task_id, limit)))
        return [_handover(r, tenant) for r in rows]
