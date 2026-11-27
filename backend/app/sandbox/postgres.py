# ruff: noqa: S608, E501
"""PostgreSQL sandbox repository as ``nexoro_app`` (DECISIONS S3b, migration ``sb1_0001``). One short
transaction per call under the signed tenant context. ``open`` locks the task's claim row FOR SHARE
and inserts in the same transaction; ``close`` updates only a row that is still running."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb
from sqlalchemy.engine import Connection, Engine

from app.core.security.contracts import TenantPrincipal
from app.db.tenant_context import TenantContextSigner
from app.db.tenant_tx import run_in_tenant_transaction
from app.memory.postgres import _FENCE_TASK, Row, _build, _corrupt, _one, _rows
from app.memory.repository import ClaimFence
from app.sandbox.models import SandboxExecution
from app.sandbox.repository import NewSandbox, SandboxClose
from app.skills.errors import ConflictError

_COLUMNS = (
    "id, tenant_id, task_id, attempt, worker, agent_id, agent_version, backend, isolation, limits, "
    "status, outcome_code, opened_at, closed_at, wall_ms, steps_run, tool_calls, denied_calls, "
    "output_bytes, cleanup, created_by"
).split(", ")
SANDBOX = ", ".join(_COLUMNS)
_INSERT = (
    "INSERT INTO nexoro.sandbox_executions (id, tenant_id, task_id, attempt, worker, agent_id, "
    "agent_version, backend, isolation, limits, created_by) "
    f"VALUES ({', '.join(['%s'] * 11)}) RETURNING {SANDBOX}"
)
_CLOSE = (
    "UPDATE nexoro.sandbox_executions SET status = %s, outcome_code = %s, closed_at = pg_catalog.now(), "
    "wall_ms = %s, steps_run = %s, tool_calls = %s, denied_calls = %s, output_bytes = %s, cleanup = %s "
    f"WHERE tenant_id = %s AND id = %s AND status = 'running' RETURNING {SANDBOX}"
)
_GET = f"SELECT {SANDBOX} FROM nexoro.sandbox_executions WHERE tenant_id = %s AND id = %s"
_REAP = (
    "UPDATE nexoro.sandbox_executions SET status = 'abandoned', closed_at = pg_catalog.now(), cleanup = 'failed' "
    "WHERE tenant_id = %s AND status = 'running' AND opened_at < %s RETURNING id"
)
_KNOWN = {"23505": ConflictError}


def _sandbox(row: Row, tenant: UUID) -> SandboxExecution:
    return _build(SandboxExecution, _COLUMNS, row, tenant)


class PostgresSandboxRepository:
    durable = True

    def __init__(self, engine: Engine, signer: TenantContextSigner) -> None:
        self._engine = engine
        self._signer = signer

    def _run(self, principal: TenantPrincipal, work: Any) -> Any:
        return run_in_tenant_transaction(self._engine, self._signer, principal, work, _KNOWN)

    def open(
        self, principal: TenantPrincipal, new: NewSandbox, fence: ClaimFence
    ) -> SandboxExecution | None:
        tenant = principal.tenant.tenant_id
        params = (
            uuid4(), tenant, new.task_id, new.attempt, new.worker, new.agent_id, new.agent_version,
            new.backend, new.isolation, Jsonb(new.limits.model_dump(mode="json")), principal.user_id,
        )  # fmt: skip

        def work(c: Connection) -> SandboxExecution | None:
            # the claim row stays locked until commit: a takeover waits for this insert
            if not _rows(c, _FENCE_TASK, (tenant, fence.task_id, fence.worker, fence.attempt)):
                return None
            row = _one(_rows(c, _INSERT, params))
            if row is None:
                raise _corrupt()
            return _sandbox(row, tenant)

        result: SandboxExecution | None = self._run(principal, work)
        return result

    def close(
        self, principal: TenantPrincipal, sandbox_id: UUID, done: SandboxClose
    ) -> SandboxExecution | None:
        tenant = principal.tenant.tenant_id
        args = (
            done.status.value, done.outcome_code, done.wall_ms, done.steps_run, done.tool_calls,
            done.denied_calls, done.output_bytes, done.cleanup, tenant, sandbox_id,
        )  # fmt: skip
        rows: list[Row] = self._run(principal, lambda c: _rows(c, _CLOSE, args))
        found = _one(rows)
        return _sandbox(found, tenant) if found else None

    def get(self, principal: TenantPrincipal, sandbox_id: UUID) -> SandboxExecution | None:
        tenant = principal.tenant.tenant_id
        rows: list[Row] = self._run(principal, lambda c: _rows(c, _GET, (tenant, sandbox_id)))
        found = _one(rows)
        return _sandbox(found, tenant) if found else None

    def list_executions(
        self, principal: TenantPrincipal, task_id: UUID | None, limit: int
    ) -> list[SandboxExecution]:
        tenant = principal.tenant.tenant_id
        where, params = ["tenant_id = %s"], [tenant]
        if task_id is not None:
            where.append("task_id = %s")
            params.append(task_id)
        sql = f"SELECT {SANDBOX} FROM nexoro.sandbox_executions WHERE {' AND '.join(where)} ORDER BY opened_at DESC, id LIMIT %s"
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, (*params, limit)))
        return [_sandbox(r, tenant) for r in rows]

    def list_running(
        self, principal: TenantPrincipal, opened_before: datetime, limit: int
    ) -> list[SandboxExecution]:
        tenant = principal.tenant.tenant_id
        sql = (
            f"SELECT {SANDBOX} FROM nexoro.sandbox_executions WHERE tenant_id = %s "
            "AND status = 'running' AND opened_at < %s ORDER BY opened_at, id LIMIT %s"
        )
        rows: list[Row] = self._run(
            principal, lambda c: _rows(c, sql, (tenant, opened_before, limit))
        )
        return [_sandbox(r, tenant) for r in rows]

    def reap(self, principal: TenantPrincipal, opened_before: datetime) -> int:
        tenant = principal.tenant.tenant_id
        rows: list[Row] = self._run(principal, lambda c: _rows(c, _REAP, (tenant, opened_before)))
        return len(rows)
