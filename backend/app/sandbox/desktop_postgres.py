# ruff: noqa: S608, E501
"""PostgreSQL desktops repository as ``nexoro_app`` (migration ``dk1_0001``). One short transaction per call
under the signed tenant context. The database refuses a second live desktop for an agent (23505) and another
agent's task (23503 -> ConflictError)."""

from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.engine import Connection, Engine

from app.core.security.contracts import TenantPrincipal
from app.db.tenant_context import TenantContextSigner
from app.db.tenant_tx import run_in_tenant_transaction
from app.entitlements import current, serialise
from app.memory.postgres import Row, _build, _one, _rows
from app.sandbox.desktop import BUSY, ENDED, Desktop, DesktopError, DesktopState, require_room
from app.skills.errors import ConflictError

_COLUMNS = (
    "id, tenant_id, agent_id, backend, state, attached_task_id, created_at, last_health_at, health_misses, "
    "closed_at, close_reason, created_by"
).split(", ")
DESKTOP = ", ".join(_COLUMNS)
_TABLE = "nexoro.agent_desktops"
_ENDED = ", ".join(f"'{s.value}'" for s in ENDED)
_LIVE = f"tenant_id = %s AND state NOT IN ({_ENDED})"
_CLOSE = (
    f"UPDATE {_TABLE} SET state = %s, attached_task_id = NULL, closed_at = pg_catalog.now(), "
    f"close_reason = %s WHERE {_LIVE} AND attached_task_id = %s RETURNING id"
)


class PostgresDesktopRepository:
    def __init__(self, engine: Engine, signer: TenantContextSigner) -> None:
        self._engine, self._signer = engine, signer

    def _run(self, principal: TenantPrincipal, work: Any) -> Any:
        return run_in_tenant_transaction(
            self._engine, self._signer, principal, work, {"23503": ConflictError}
        )

    def open(
        self, principal: TenantPrincipal, agent_id: UUID, task_id: UUID, backend: str
    ) -> Desktop:
        tenant = principal.tenant.tenant_id

        def work(c: Connection) -> list[Row]:
            serialise(c, f"desktops:{tenant}")  # two workers cannot both take the last place
            _rows(c, _CLOSE, (DesktopState.CLOSED.value, "replaced", tenant, task_id))
            live = _rows(c, f"SELECT agent_id FROM {_TABLE} WHERE {_LIVE}", (tenant,))
            require_room(current(c, tenant).max_desktops, len(live))
            if any(row[0] == agent_id for row in live):
                raise DesktopError(BUSY)
            desktop = uuid4()
            c.exec_driver_sql(
                f"INSERT INTO {_TABLE} (id, tenant_id, agent_id, backend, created_by) VALUES (%s, %s, %s, %s, %s)",
                (desktop, tenant, agent_id, backend, principal.user_id),
            )
            return _rows(
                c,
                f"UPDATE {_TABLE} SET state = 'busy', attached_task_id = %s WHERE id = %s RETURNING {DESKTOP}",
                (task_id, desktop),
            )

        row = _one(self._run(principal, work))
        if row is None:
            raise ConflictError
        return _build(Desktop, _COLUMNS, row, tenant)

    def list_live(self, principal: TenantPrincipal) -> list[Desktop]:
        tenant = principal.tenant.tenant_id
        sql = f"SELECT {DESKTOP} FROM {_TABLE} WHERE {_LIVE} ORDER BY created_at, id"
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, (tenant,)))
        return [_build(Desktop, _COLUMNS, r, tenant) for r in rows]

    def close(
        self, principal: TenantPrincipal, task_id: UUID, reason: str, *, failed: bool = False
    ) -> bool:
        state = DesktopState.FAILED if failed else DesktopState.CLOSED
        params = (state.value, reason, principal.tenant.tenant_id, task_id)
        return bool(self._run(principal, lambda c: _rows(c, _CLOSE, params)))

    def health(self, principal: TenantPrincipal, task_id: UUID, ok: bool) -> int | None:
        change = (
            "health_misses = 0, last_health_at = pg_catalog.now()"
            if ok
            else "health_misses = health_misses + 1"
        )
        sql = f"UPDATE {_TABLE} SET {change} WHERE {_LIVE} AND attached_task_id = %s RETURNING health_misses"
        row = _one(
            self._run(principal, lambda c: _rows(c, sql, (principal.tenant.tenant_id, task_id)))
        )
        return int(row[0]) if row else None
