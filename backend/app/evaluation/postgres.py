# ruff: noqa: S608 - every interpolation is a module constant or a fixed fragment, never input
"""PostgreSQL evaluation repository as ``nexoro_app`` (DECISIONS S3b, migration ``ev1_0001``).

One transaction per call under the signed tenant context; RLS isolates the tenant and every
statement also names ``tenant_id``. Evaluations are inserted and read, never updated or deleted."""

from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb
from sqlalchemy.engine import Connection, Engine

from app.core.security.contracts import TenantNotFoundError, TenantPrincipal
from app.db.tenant_context import TenantContextSigner
from app.db.tenant_tx import run_in_tenant_transaction
from app.evaluation.models import Evaluation, Verdict
from app.memory.postgres import Row, _build, _corrupt, _one, _rows
from app.skills.errors import ConflictError

_COLUMNS = (
    "id, tenant_id, task_id, agent_id, profile, config_digest, threshold, verdict, score, "
    "criteria, config, metrics, created_by, created_at"
).split(", ")
EVALUATION = ", ".join(_COLUMNS)

_INSERT = (
    "INSERT INTO nexoro.task_evaluations (id, tenant_id, task_id, agent_id, profile, "
    "config_digest, threshold, verdict, score, criteria, config, metrics, created_by) "
    f"VALUES ({', '.join(['%s'] * 13)}) RETURNING {EVALUATION}"
)
_FIND = (
    f"SELECT {EVALUATION} FROM nexoro.task_evaluations WHERE tenant_id = %s AND task_id = %s "
    "AND profile = %s AND config_digest = %s"
)
_GET = f"SELECT {EVALUATION} FROM nexoro.task_evaluations WHERE tenant_id = %s AND id = %s"
_KNOWN = {"23505": ConflictError, "23503": TenantNotFoundError}


def _evaluation(row: Row, tenant: UUID) -> Evaluation:
    return _build(Evaluation, _COLUMNS, row, tenant)


class PostgresEvaluationRepository:
    def __init__(self, engine: Engine, signer: TenantContextSigner) -> None:
        self._engine = engine
        self._signer = signer

    def _run(self, principal: TenantPrincipal, work: Any) -> Any:
        return run_in_tenant_transaction(self._engine, self._signer, principal, work, _KNOWN)

    def insert(self, principal: TenantPrincipal, new: Evaluation) -> Evaluation:
        tenant = principal.tenant.tenant_id
        params = (
            new.id,
            tenant,  # the caller's tenant and identity, whatever the model says
            new.task_id,
            new.agent_id,
            new.profile,
            new.config_digest,
            new.threshold,
            new.verdict.value,
            new.score,
            Jsonb([c.model_dump(mode="json") for c in new.criteria]),
            Jsonb(new.config),
            Jsonb(new.metrics),
            principal.user_id,
        )

        def work(c: Connection) -> Evaluation:
            stored = _one(_rows(c, _INSERT, params))
            if stored is None:
                raise _corrupt()
            return _evaluation(stored, tenant)

        result: Evaluation = self._run(principal, work)
        return result

    def find(
        self, principal: TenantPrincipal, task_id: UUID, profile: str, config_digest: str
    ) -> Evaluation | None:
        tenant = principal.tenant.tenant_id
        args = (tenant, task_id, profile, config_digest)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, _FIND, args))
        found = _one(rows)
        return _evaluation(found, tenant) if found else None

    def get(self, principal: TenantPrincipal, evaluation_id: UUID) -> Evaluation | None:
        tenant = principal.tenant.tenant_id
        rows: list[Row] = self._run(principal, lambda c: _rows(c, _GET, (tenant, evaluation_id)))
        found = _one(rows)
        return _evaluation(found, tenant) if found else None

    def list(
        self,
        principal: TenantPrincipal,
        *,
        task_id: UUID | None,
        agent_id: UUID | None,
        verdict: Verdict | None,
        limit: int,
    ) -> list[Evaluation]:
        tenant = principal.tenant.tenant_id
        where: list[str] = ["tenant_id = %s"]
        params: list[Any] = [tenant]
        for column, value in (
            ("task_id", task_id),
            ("agent_id", agent_id),
            ("verdict", verdict.value if verdict else None),
        ):
            if value is not None:
                where.append(f"{column} = %s")
                params.append(value)
        sql = (
            f"SELECT {EVALUATION} FROM nexoro.task_evaluations WHERE {' AND '.join(where)} "
            "ORDER BY created_at DESC, id DESC LIMIT %s"
        )
        args = (*params, limit)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, args))
        return [_evaluation(r, tenant) for r in rows]
