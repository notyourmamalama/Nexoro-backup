# ruff: noqa: S608, E501 - every interpolation is a module constant or a fixed fragment, never input
"""PostgreSQL draft ledger as ``nexoro_app`` (migration ``dl1_0001``, not applied by this change).

Each call is ONE transaction under the signed tenant context. ``UNIQUE (tenant_id, event_id)`` is what
makes two concurrent attempts for one email safe: ``INSERT ... ON CONFLICT DO NOTHING`` lets exactly one
through, and a ``failed`` row is taken over by a single conditional ``UPDATE``. No provider call is made
inside any of these transactions."""

from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.engine import Connection as SqlConnection
from sqlalchemy.engine import Engine

from app.comms.drafts import DraftRecord, DraftState
from app.core.security.contracts import TenantNotFoundError, TenantPrincipal
from app.db.tenant_context import TenantContextSigner
from app.db.tenant_tx import run_in_tenant_transaction
from app.memory.postgres import _build, _one, _rows
from app.skills.errors import ConflictError

_COLUMNS = (
    "id, tenant_id, event_id, channel_id, task_id, agent_id, state, provider_draft_id, thread_id, "
    "error_code, source, created_at, updated_at"
).split(", ")
_C = ", ".join(_COLUMNS)
_INSERT = (
    "INSERT INTO nexoro.channel_drafts (id, tenant_id, event_id, channel_id, task_id, agent_id, created_by) "
    f"VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (tenant_id, event_id) DO NOTHING RETURNING {_C}"
)
_TAKE_OVER = (
    "UPDATE nexoro.channel_drafts SET state = 'creating', task_id = %s, agent_id = %s, error_code = NULL, "
    "updated_at = pg_catalog.now() WHERE tenant_id = %s AND event_id = %s AND state = 'failed' "
    f"RETURNING {_C}"
)
_GET = f"SELECT {_C} FROM nexoro.channel_drafts WHERE tenant_id = %s AND event_id = %s"
_UNRESOLVED = (
    f"SELECT {_C} FROM nexoro.channel_drafts WHERE tenant_id = %s AND state IN ('creating', 'uncertain') "
    "ORDER BY created_at, id LIMIT %s"
)
_FINISH = (
    "UPDATE nexoro.channel_drafts SET state = %s, provider_draft_id = %s, thread_id = %s, error_code = %s, "
    "updated_at = pg_catalog.now() WHERE tenant_id = %s AND event_id = %s AND task_id = %s "
    f"AND state IN ('creating', 'uncertain') RETURNING {_C}"
)
_DISPATCH = (
    "UPDATE nexoro.channel_drafts SET state = 'uncertain', error_code = 'dispatched', "
    "updated_at = pg_catalog.now() WHERE tenant_id = %s AND event_id = %s AND id = %s AND task_id = %s "
    "AND state = 'creating' AND provider_draft_id IS NULL RETURNING id"
)
_RECONCILE = (
    "UPDATE nexoro.channel_drafts SET state = 'created', provider_draft_id = %s, thread_id = %s, "
    "error_code = NULL, source = 'reconciled', task_id = %s, agent_id = %s, updated_at = pg_catalog.now(), "
    "reconciled_by = %s, reconciled_at = pg_catalog.now() "
    "WHERE tenant_id = %s AND event_id = %s AND state IN ('creating', 'uncertain', 'failed') "
    f"RETURNING {_C}"
)
_KNOWN = {
    "23505": ConflictError,  # the provider draft is already recorded for another email
    "23503": TenantNotFoundError,  # no such event, channel, task or agent in this tenant
}


class PostgresDraftLedger:
    def __init__(self, engine: Engine, signer: TenantContextSigner) -> None:
        self._engine = engine
        self._signer = signer

    def _run(self, principal: TenantPrincipal, work: Any) -> Any:
        return run_in_tenant_transaction(self._engine, self._signer, principal, work, _KNOWN)

    @staticmethod
    def _record(row: Any, tenant: UUID) -> DraftRecord:
        return _build(DraftRecord, _COLUMNS, row, tenant)

    def begin(
        self,
        principal: TenantPrincipal,
        *,
        event_id: UUID,
        channel_id: UUID,
        task_id: UUID,
        agent_id: UUID,
    ) -> tuple[DraftRecord, bool]:
        tenant = principal.tenant.tenant_id

        def work(c: SqlConnection) -> tuple[DraftRecord, bool]:
            made = _one(
                _rows(
                    c,
                    _INSERT,
                    (uuid4(), tenant, event_id, channel_id, task_id, agent_id, principal.user_id),
                )
            )
            if made is not None:
                return self._record(made, tenant), True
            taken = _one(_rows(c, _TAKE_OVER, (task_id, agent_id, tenant, event_id)))
            if taken is not None:
                return self._record(taken, tenant), True
            existing = _one(_rows(c, _GET, (tenant, event_id)))
            if existing is None:  # unreachable: the insert conflicted, so a row exists
                raise ConflictError
            return self._record(existing, tenant), False

        result: tuple[DraftRecord, bool] = self._run(principal, work)
        return result

    def finish(
        self,
        principal: TenantPrincipal,
        event_id: UUID,
        task_id: UUID,
        *,
        state: DraftState,
        provider_draft_id: str | None = None,
        thread_id: str | None = None,
        error_code: str | None = None,
    ) -> DraftRecord | None:
        tenant = principal.tenant.tenant_id

        def work(c: SqlConnection) -> DraftRecord | None:
            row = _one(
                _rows(
                    c,
                    _FINISH,
                    (
                        state.value,
                        provider_draft_id,
                        thread_id,
                        error_code,
                        tenant,
                        event_id,
                        task_id,
                    ),
                )
            )
            return self._record(row, tenant) if row else None

        done: DraftRecord | None = self._run(principal, work)
        return done

    def dispatch(
        self, principal: TenantPrincipal, event_id: UUID, operation_id: UUID, task_id: UUID
    ) -> bool:
        tenant = principal.tenant.tenant_id

        def work(c: SqlConnection) -> bool:
            return _one(_rows(c, _DISPATCH, (tenant, event_id, operation_id, task_id))) is not None

        won: bool = self._run(principal, work)
        return won

    def get(self, principal: TenantPrincipal, event_id: UUID) -> DraftRecord | None:
        tenant = principal.tenant.tenant_id

        def work(c: SqlConnection) -> DraftRecord | None:
            row = _one(_rows(c, _GET, (tenant, event_id)))
            return self._record(row, tenant) if row else None

        found: DraftRecord | None = self._run(principal, work)
        return found

    def list_unresolved(self, principal: TenantPrincipal, limit: int) -> list[DraftRecord]:
        tenant = principal.tenant.tenant_id

        def work(c: SqlConnection) -> list[DraftRecord]:
            return [self._record(row, tenant) for row in _rows(c, _UNRESOLVED, (tenant, limit))]

        found: list[DraftRecord] = self._run(principal, work)
        return found

    def record_reconciled(
        self,
        principal: TenantPrincipal,
        *,
        event_id: UUID,
        channel_id: UUID,
        task_id: UUID,
        agent_id: UUID,
        provider_draft_id: str,
        thread_id: str | None,
    ) -> DraftRecord | None:
        tenant = principal.tenant.tenant_id

        def work(c: SqlConnection) -> DraftRecord | None:
            _rows(
                c,
                _INSERT,
                (uuid4(), tenant, event_id, channel_id, task_id, agent_id, principal.user_id),
            )
            row = _one(
                _rows(
                    c,
                    _RECONCILE,
                    (
                        provider_draft_id,
                        thread_id,
                        task_id,
                        agent_id,
                        principal.user_id,
                        tenant,
                        event_id,
                    ),
                )
            )
            return self._record(row, tenant) if row else None

        done: DraftRecord | None = self._run(principal, work)
        return done
