# ruff: noqa: S608, E501
"""PostgreSQL desktops repository as ``nexoro_app`` (migration ``dk1_0001``). One short transaction per call
under the signed tenant context. A move is a compare-and-set on the state; the database refuses a second live
desktop for an agent (23505 -> ConflictError) and another agent's task (23503 -> ConflictError)."""

from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.engine import Engine

from app.core.security.contracts import TenantPrincipal
from app.db.tenant_context import TenantContextSigner
from app.db.tenant_tx import run_in_tenant_transaction
from app.memory.postgres import Row, _build, _one, _rows
from app.sandbox.desktop import ENDED, Desktop, DesktopState
from app.skills.errors import ConflictError

_COLUMNS = (
    "id, tenant_id, agent_id, backend, state, attached_task_id, created_at, last_health_at, health_misses, "
    "closed_at, close_reason, created_by"
).split(", ")
DESKTOP = ", ".join(_COLUMNS)
_TABLE = "nexoro.agent_desktops"
_ENDED = ", ".join(f"'{s.value}'" for s in ENDED)
_KNOWN = {"23505": ConflictError, "23503": ConflictError}


class PostgresDesktopRepository:
    def __init__(self, engine: Engine, signer: TenantContextSigner) -> None:
        self._engine, self._signer = engine, signer

    def _run(self, principal: TenantPrincipal, work: Any) -> Any:
        return run_in_tenant_transaction(self._engine, self._signer, principal, work, _KNOWN)

    def _one(self, principal: TenantPrincipal, sql: str, params: tuple[Any, ...]) -> Desktop | None:
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, params))
        found = _one(rows)
        return _build(Desktop, _COLUMNS, found, principal.tenant.tenant_id) if found else None

    def create(self, principal: TenantPrincipal, agent_id: UUID, backend: str) -> Desktop:
        tenant = principal.tenant.tenant_id
        sql = f"INSERT INTO {_TABLE} (id, tenant_id, agent_id, backend, created_by) VALUES (%s, %s, %s, %s, %s) RETURNING {DESKTOP}"
        row = self._one(principal, sql, (uuid4(), tenant, agent_id, backend, principal.user_id))
        if row is None:
            raise ConflictError
        return row

    def list_live(self, principal: TenantPrincipal) -> list[Desktop]:
        tenant = principal.tenant.tenant_id
        sql = f"SELECT {DESKTOP} FROM {_TABLE} WHERE tenant_id = %s AND state NOT IN ({_ENDED}) ORDER BY created_at, id"
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, (tenant,)))
        return [_build(Desktop, _COLUMNS, r, tenant) for r in rows]

    def max_desktops(self, principal: TenantPrincipal) -> int | None:
        sql = "SELECT max_desktops FROM nexoro.tenant_entitlements WHERE tenant_id = %s"
        rows: list[Row] = self._run(
            principal, lambda c: _rows(c, sql, (principal.tenant.tenant_id,))
        )
        return rows[0][0] if rows else None

    def get_live(self, principal: TenantPrincipal, agent_id: UUID) -> Desktop | None:
        return next((d for d in self.list_live(principal) if d.agent_id == agent_id), None)

    def move(
        self,
        principal: TenantPrincipal,
        desktop_id: UUID,
        expect: tuple[DesktopState, ...],
        to: DesktopState,
        *,
        task_id: UUID | None = None,
        reason: str | None = None,
    ) -> Desktop | None:
        ended = to in ENDED
        sql = (
            f"UPDATE {_TABLE} SET state = %s, attached_task_id = %s, closed_at = {'pg_catalog.now()' if ended else 'NULL'}, "
            "close_reason = COALESCE(%s, close_reason) "
            f"WHERE tenant_id = %s AND id = %s AND state = ANY(%s) RETURNING {DESKTOP}"
        )
        params = (
            to.value, task_id if to is DesktopState.BUSY else None, reason if ended else None,
            principal.tenant.tenant_id, desktop_id, [s.value for s in expect],
        )  # fmt: skip
        return self._one(principal, sql, params)

    def health(self, principal: TenantPrincipal, desktop_id: UUID, ok: bool) -> Desktop | None:
        change = (
            "health_misses = 0, last_health_at = pg_catalog.now()"
            if ok
            else "health_misses = health_misses + 1"
        )
        sql = f"UPDATE {_TABLE} SET {change} WHERE tenant_id = %s AND id = %s AND state NOT IN ({_ENDED}) RETURNING {DESKTOP}"
        return self._one(principal, sql, (principal.tenant.tenant_id, desktop_id))
