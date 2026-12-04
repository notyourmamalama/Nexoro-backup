# ruff: noqa: S608, E501 - every interpolation is a module constant, never input
"""PostgreSQL reply-proposal repository as ``nexoro_app`` (migration ``rp1_0001``).

One transaction per call under the signed tenant context. The content columns are insert-only at the
privilege level; the review and outcome transitions are compare-and-set updates (``WHERE status = ...
RETURNING``), so two concurrent reviewers or two concurrent outcome recorders cannot both win: the
loser reads the winner's row. One proposal per originating task is a UNIQUE constraint."""

from typing import Any
from uuid import UUID

from sqlalchemy.engine import Connection as SqlConnection
from sqlalchemy.engine import Engine

from app.comms.replies import NewReply, ReplyProposal, ReplyStatus
from app.core.security.contracts import TenantNotFoundError, TenantPrincipal
from app.db.tenant_context import TenantContextSigner
from app.db.tenant_tx import run_in_tenant_transaction
from app.memory.postgres import _build, _corrupt, _one, _rows
from app.skills.errors import ConflictError

_COLUMNS = (
    "id, tenant_id, agent_id, channel_id, event_id, origin_task_id, send_task_id, approval_id, "
    "recipient, subject, body, inbox_address, inbox_external_id, payload_digest, blocked_reason, "
    "status, reviewer_id, decided_at, decision_reason, error_code, message_id, sent_at, created_by, "
    "created_at, updated_at"
).split(", ")
COLS = ", ".join(_COLUMNS)

_INSERT = (
    "INSERT INTO nexoro.reply_proposals (id, tenant_id, agent_id, channel_id, event_id, "
    "origin_task_id, send_task_id, approval_id, recipient, subject, body, inbox_address, "
    "inbox_external_id, payload_digest, blocked_reason, created_by) "
    f"VALUES ({', '.join(['%s'] * 16)}) ON CONFLICT (tenant_id, origin_task_id) DO NOTHING "
    f"RETURNING {COLS}"
)
_GET = f"SELECT {COLS} FROM nexoro.reply_proposals WHERE tenant_id = %s AND id = %s"
_BY_ORIGIN = (
    f"SELECT {COLS} FROM nexoro.reply_proposals WHERE tenant_id = %s AND origin_task_id = %s"
)
_LIST = (
    f"SELECT {COLS} FROM nexoro.reply_proposals WHERE tenant_id = %s "
    "AND (%s::text IS NULL OR status = %s::text) ORDER BY created_at, id LIMIT %s"
)
_DECIDE = (
    "UPDATE nexoro.reply_proposals SET status = %s, reviewer_id = %s, decided_at = pg_catalog.now(), "
    "decision_reason = %s, updated_at = pg_catalog.now() "
    f"WHERE tenant_id = %s AND id = %s AND status = 'pending' RETURNING {COLS}"
)
_FINISH = (
    "UPDATE nexoro.reply_proposals SET status = %s, error_code = %s, message_id = %s, "
    "sent_at = CASE WHEN %s THEN pg_catalog.now() ELSE NULL END, updated_at = pg_catalog.now() "
    f"WHERE tenant_id = %s AND id = %s AND status IN ('pending', 'approved') RETURNING {COLS}"
)
_RESOLVE = (
    "UPDATE nexoro.reply_proposals SET status = %s, error_code = %s, message_id = %s, "
    "decision_reason = %s, "
    "sent_at = CASE WHEN %s THEN pg_catalog.now() ELSE NULL END, updated_at = pg_catalog.now() "
    "WHERE tenant_id = %s AND id = %s AND status = 'failed' AND error_code = 'outcome_unknown' "
    f"RETURNING {COLS}"
)
_OPEN = (
    f"SELECT {COLS} FROM nexoro.reply_proposals WHERE tenant_id = %s AND send_task_id IS NOT NULL "
    "AND status IN ('pending', 'approved') ORDER BY created_at, id LIMIT %s"
)

_KNOWN = {
    "23505": ConflictError,
    "23503": TenantNotFoundError,  # an agent, channel, event or task of another tenant
}


class PostgresReplyRepository:
    def __init__(self, engine: Engine, signer: TenantContextSigner) -> None:
        self._engine = engine
        self._signer = signer

    def _run(self, principal: TenantPrincipal, work: Any) -> Any:
        return run_in_tenant_transaction(self._engine, self._signer, principal, work, _KNOWN)

    def _one(
        self, principal: TenantPrincipal, sql: str, params: tuple[Any, ...]
    ) -> ReplyProposal | None:
        tenant = principal.tenant.tenant_id

        def work(c: SqlConnection) -> ReplyProposal | None:
            row = _one(_rows(c, sql, params))
            return _build(ReplyProposal, _COLUMNS, row, tenant) if row else None

        found: ReplyProposal | None = self._run(principal, work)
        return found

    def insert(self, principal: TenantPrincipal, new: NewReply) -> tuple[ReplyProposal, bool]:
        tenant = principal.tenant.tenant_id
        params = (
            new.id, tenant, new.agent_id, new.channel_id, new.event_id, new.origin_task_id,
            new.send_task_id, new.approval_id, new.recipient, new.subject, new.body,
            new.inbox_address, new.inbox_external_id, new.payload_digest, new.blocked_reason,
            principal.user_id,
        )  # fmt: skip

        def work(c: SqlConnection) -> tuple[ReplyProposal, bool]:
            row = _one(_rows(c, _INSERT, params))
            if row is not None:
                return _build(ReplyProposal, _COLUMNS, row, tenant), True
            existing = _one(_rows(c, _BY_ORIGIN, (tenant, new.origin_task_id)))
            if existing is None:
                raise _corrupt()
            return _build(ReplyProposal, _COLUMNS, existing, tenant), False

        result: tuple[ReplyProposal, bool] = self._run(principal, work)
        return result

    def get(self, principal: TenantPrincipal, reply_id: UUID) -> ReplyProposal | None:
        return self._one(principal, _GET, (principal.tenant.tenant_id, reply_id))

    def find_by_origin(self, principal: TenantPrincipal, task_id: UUID) -> ReplyProposal | None:
        return self._one(principal, _BY_ORIGIN, (principal.tenant.tenant_id, task_id))

    def list_replies(
        self, principal: TenantPrincipal, status: ReplyStatus | None, limit: int
    ) -> list[ReplyProposal]:
        tenant = principal.tenant.tenant_id
        wanted = status.value if status is not None else None

        def work(c: SqlConnection) -> list[ReplyProposal]:
            rows = _rows(c, _LIST, (tenant, wanted, wanted, limit))
            return [_build(ReplyProposal, _COLUMNS, r, tenant) for r in rows]

        listed: list[ReplyProposal] = self._run(principal, work)
        return listed

    def decide(
        self, principal: TenantPrincipal, reply_id: UUID, *, status: ReplyStatus, reason: str | None
    ) -> ReplyProposal | None:
        tenant = principal.tenant.tenant_id
        return self._one(
            principal, _DECIDE, (status.value, principal.user_id, reason, tenant, reply_id)
        )

    def finish(
        self,
        principal: TenantPrincipal,
        reply_id: UUID,
        *,
        status: ReplyStatus,
        error_code: str | None,
        message_id: str | None,
    ) -> ReplyProposal | None:
        tenant = principal.tenant.tenant_id
        params = (
            status.value,
            error_code,
            message_id,
            status is ReplyStatus.SENT,
            tenant,
            reply_id,
        )
        return self._one(principal, _FINISH, params)

    def resolve_uncertain(
        self,
        principal: TenantPrincipal,
        reply_id: UUID,
        *,
        status: ReplyStatus,
        error_code: str | None,
        message_id: str | None,
        note: str | None,
    ) -> ReplyProposal | None:
        tenant = principal.tenant.tenant_id
        params = (
            status.value,
            error_code,
            message_id,
            note,
            status is ReplyStatus.SENT,
            tenant,
            reply_id,
        )
        return self._one(principal, _RESOLVE, params)

    def open_sends(self, principal: TenantPrincipal, limit: int) -> list[ReplyProposal]:
        tenant = principal.tenant.tenant_id

        def work(c: SqlConnection) -> list[ReplyProposal]:
            return [
                _build(ReplyProposal, _COLUMNS, r, tenant) for r in _rows(c, _OPEN, (tenant, limit))
            ]

        listed: list[ReplyProposal] = self._run(principal, work)
        return listed
