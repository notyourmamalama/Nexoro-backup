# ruff: noqa: S608, E501 - every interpolation is a module constant or a fixed fragment, never input
"""PostgreSQL channel repository as ``nexoro_app`` (migration ``ai1_0001``).

Each call is ONE transaction under the signed tenant context (``app.db.tenant_tx``); row-level
security isolates the tenant and every statement also names ``tenant_id``. Composite foreign keys
make a channel on another tenant's connection, or an assignment of another tenant's agent or
channel, impossible; the UNIQUE constraint on (tenant, channel, provider event id) is what makes
duplicate webhook deliveries safe under concurrency: the loser of a race reads the winner's row."""

from typing import Any
from uuid import UUID

from sqlalchemy.engine import Connection as SqlConnection
from sqlalchemy.engine import Engine

from app.comms.models import (
    PLANNER_PROVIDERS,
    Assignment,
    Channel,
    ChannelEvent,
    EventOwner,
    EventStatus,
    NewChannel,
    NewChannelEvent,
)
from app.core.security.contracts import TenantNotFoundError, TenantPrincipal
from app.db.tenant_context import TenantContextSigner
from app.db.tenant_tx import run_in_tenant_transaction
from app.memory.postgres import _build, _corrupt, _one, _rows
from app.skills.errors import ConflictError

_CHANNEL_COLUMNS = (
    "id, tenant_id, connection_id, kind, provider, external_id, address, shared, status, "
    "created_by, created_at"
).split(", ")
_ASSIGNMENT_COLUMNS = "channel_id, agent_id, tenant_id, can_send, granted_by, created_at".split(
    ", "
)
_EVENT_COLUMNS = (
    "id, tenant_id, channel_id, event_id, message_id, thread_id, sender, subject, text, "
    "received_at, created_at, status, attempts, task_id, error_code, processed_at, "
    "next_attempt_at, claimed_by, claim_expires_at"
).split(", ")
CHANNEL, ASSIGNMENT, EVENT = (
    ", ".join(_CHANNEL_COLUMNS),
    ", ".join(_ASSIGNMENT_COLUMNS),
    ", ".join(_EVENT_COLUMNS),
)

_INSERT_CHANNEL = (
    "INSERT INTO nexoro.channels (id, tenant_id, connection_id, kind, provider, external_id, "
    f"address, shared, created_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING {CHANNEL}"
)
_GET_CHANNEL = f"SELECT {CHANNEL} FROM nexoro.channels WHERE tenant_id = %s AND id = %s"
_LIST_CHANNELS = (
    f"SELECT {CHANNEL} FROM nexoro.channels WHERE tenant_id = %s ORDER BY created_at, id"
)
_FIND = (
    f"SELECT {CHANNEL} FROM nexoro.channels WHERE tenant_id = %s AND connection_id = %s "
    "AND external_id = %s"
)
_DEACTIVATE = (
    "UPDATE nexoro.channels SET status = 'deactivated' WHERE tenant_id = %s AND id = %s "
    f"RETURNING {CHANNEL}"
)
_INSERT_ASSIGNMENT = (
    "INSERT INTO nexoro.channel_agents (channel_id, agent_id, tenant_id, can_send, granted_by) "
    f"VALUES (%s, %s, %s, %s, %s) RETURNING {ASSIGNMENT}"
)
_SET_SEND = (
    "UPDATE nexoro.channel_agents SET can_send = %s WHERE tenant_id = %s AND channel_id = %s "
    f"AND agent_id = %s RETURNING {ASSIGNMENT}"
)
_DELETE_ASSIGNMENT = (
    "DELETE FROM nexoro.channel_agents WHERE tenant_id = %s AND channel_id = %s AND agent_id = %s "
    "RETURNING agent_id"
)
_LIST_ASSIGNMENTS = (
    f"SELECT {ASSIGNMENT} FROM nexoro.channel_agents WHERE tenant_id = %s "
    "AND (%s::uuid IS NULL OR channel_id = %s::uuid) AND (%s::uuid IS NULL OR agent_id = %s::uuid) "
    "ORDER BY created_at, agent_id"
)
_INSERT_EVENT = (
    "INSERT INTO nexoro.channel_events (id, tenant_id, channel_id, event_id, message_id, thread_id, "
    "sender, subject, text, received_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
    f"ON CONFLICT (tenant_id, channel_id, event_id) DO NOTHING RETURNING {EVENT}"
)
_GET_EVENT = (
    f"SELECT {EVENT} FROM nexoro.channel_events WHERE tenant_id = %s AND channel_id = %s "
    "AND event_id = %s"
)
_LIST_EVENTS = (
    f"SELECT {EVENT} FROM nexoro.channel_events WHERE tenant_id = %s AND channel_id = %s "
    "ORDER BY received_at DESC, id LIMIT %s"
)

_GET_EVENT_BY_ID = f"SELECT {EVENT} FROM nexoro.channel_events WHERE tenant_id = %s AND id = %s"
_PENDING = (
    f"SELECT {EVENT} FROM nexoro.channel_events WHERE tenant_id = %s "
    "AND status IN ('received', 'failed') ORDER BY created_at, id LIMIT %s"
)
_MARK = (
    "UPDATE nexoro.channel_events SET status = %s, task_id = %s, error_code = %s, "
    "attempts = CASE WHEN %s THEN 0 ELSE attempts + %s END, "
    "processed_at = CASE WHEN %s THEN pg_catalog.now() ELSE processed_at END, "
    "next_attempt_at = CASE WHEN %s::integer IS NULL THEN NULL "
    "ELSE pg_catalog.now() + pg_catalog.make_interval(secs => %s::integer) END, "
    "claimed_by = NULL, claim_expires_at = NULL "
    f"WHERE tenant_id = %s AND id = %s AND status = ANY(%s) RETURNING {EVENT}"
)
_CLAIM = (
    "UPDATE nexoro.channel_events SET claimed_by = %s, "
    "claim_expires_at = pg_catalog.now() + pg_catalog.make_interval(secs => %s) "
    "WHERE tenant_id = %s AND id IN ("
    "SELECT id FROM nexoro.channel_events WHERE tenant_id = %s "
    "AND status IN ('received', 'failed') "
    "AND (channel_id IN (SELECT id FROM nexoro.channels WHERE tenant_id = %s AND provider = ANY(%s))) = %s "
    "AND (%s::boolean OR next_attempt_at IS NULL OR next_attempt_at <= pg_catalog.now()) "
    "AND (claim_expires_at IS NULL OR claim_expires_at <= pg_catalog.now()) "
    "ORDER BY created_at, id LIMIT %s FOR UPDATE SKIP LOCKED) "
    f"RETURNING {EVENT}"
)
_RELEASE = (
    "UPDATE nexoro.channel_events SET claimed_by = NULL, claim_expires_at = NULL "
    "WHERE tenant_id = %s AND claimed_by = %s AND id = ANY(%s)"
)
_COUNTS = "SELECT status, count(*) FROM nexoro.channel_events WHERE tenant_id = %s GROUP BY status"
_BY_STATUS = (
    f"SELECT {EVENT} FROM nexoro.channel_events WHERE tenant_id = %s AND status = %s "
    "ORDER BY created_at, id LIMIT %s"
)

_KNOWN = {
    "23505": ConflictError,  # the inbox is registered, or the agent is already assigned
    "23503": TenantNotFoundError,  # no such agent, connection or channel in this tenant
}


class PostgresChannelRepository:
    def __init__(self, engine: Engine, signer: TenantContextSigner) -> None:
        self._engine = engine
        self._signer = signer

    def _run(self, principal: TenantPrincipal, work: Any) -> Any:
        return run_in_tenant_transaction(self._engine, self._signer, principal, work, _KNOWN)

    def _channel(self, principal: TenantPrincipal, sql: str, params: tuple[Any, ...]) -> Any:
        tenant = principal.tenant.tenant_id

        def work(c: SqlConnection) -> Channel | None:
            row = _one(_rows(c, sql, params))
            return _build(Channel, _CHANNEL_COLUMNS, row, tenant) if row else None

        return self._run(principal, work)

    def insert_channel(self, principal: TenantPrincipal, new: NewChannel) -> Channel:
        params = (
            new.id,
            principal.tenant.tenant_id,
            new.connection_id,
            new.kind.value,
            new.provider,
            new.external_id,
            new.address,
            new.shared,
            principal.user_id,
        )
        channel: Channel | None = self._channel(principal, _INSERT_CHANNEL, params)
        if channel is None:
            raise _corrupt()
        return channel

    def get_channel(self, principal: TenantPrincipal, channel_id: UUID) -> Channel | None:
        found: Channel | None = self._channel(
            principal, _GET_CHANNEL, (principal.tenant.tenant_id, channel_id)
        )
        return found

    def list_channels(self, principal: TenantPrincipal) -> list[Channel]:
        tenant = principal.tenant.tenant_id

        def work(c: SqlConnection) -> list[Channel]:
            return [
                _build(Channel, _CHANNEL_COLUMNS, r, tenant)
                for r in _rows(c, _LIST_CHANNELS, (tenant,))
            ]

        listed: list[Channel] = self._run(principal, work)
        return listed

    def find_by_external(
        self, principal: TenantPrincipal, connection_id: UUID, external_id: str
    ) -> Channel | None:
        found: Channel | None = self._channel(
            principal, _FIND, (principal.tenant.tenant_id, connection_id, external_id)
        )
        return found

    def deactivate_channel(self, principal: TenantPrincipal, channel_id: UUID) -> Channel | None:
        done: Channel | None = self._channel(
            principal, _DEACTIVATE, (principal.tenant.tenant_id, channel_id)
        )
        return done

    def _assignment(self, principal: TenantPrincipal, sql: str, params: tuple[Any, ...]) -> Any:
        tenant = principal.tenant.tenant_id

        def work(c: SqlConnection) -> Assignment | None:
            row = _one(_rows(c, sql, params))
            return _build(Assignment, _ASSIGNMENT_COLUMNS, row, tenant) if row else None

        return self._run(principal, work)

    def assign(
        self, principal: TenantPrincipal, channel_id: UUID, agent_id: UUID, can_send: bool
    ) -> Assignment:
        params = (channel_id, agent_id, principal.tenant.tenant_id, can_send, principal.user_id)
        row: Assignment | None = self._assignment(principal, _INSERT_ASSIGNMENT, params)
        if row is None:
            raise _corrupt()
        return row

    def set_can_send(
        self, principal: TenantPrincipal, channel_id: UUID, agent_id: UUID, can_send: bool
    ) -> Assignment | None:
        changed: Assignment | None = self._assignment(
            principal, _SET_SEND, (can_send, principal.tenant.tenant_id, channel_id, agent_id)
        )
        return changed

    def unassign(self, principal: TenantPrincipal, channel_id: UUID, agent_id: UUID) -> bool:
        tenant = principal.tenant.tenant_id

        def work(c: SqlConnection) -> bool:
            return bool(_rows(c, _DELETE_ASSIGNMENT, (tenant, channel_id, agent_id)))

        removed: bool = self._run(principal, work)
        return removed

    def list_assignments(
        self,
        principal: TenantPrincipal,
        *,
        channel_id: UUID | None = None,
        agent_id: UUID | None = None,
    ) -> list[Assignment]:
        tenant = principal.tenant.tenant_id

        def work(c: SqlConnection) -> list[Assignment]:
            rows = _rows(c, _LIST_ASSIGNMENTS, (tenant, channel_id, channel_id, agent_id, agent_id))
            return [_build(Assignment, _ASSIGNMENT_COLUMNS, r, tenant) for r in rows]

        listed: list[Assignment] = self._run(principal, work)
        return listed

    def insert_event(
        self, principal: TenantPrincipal, new: NewChannelEvent
    ) -> tuple[ChannelEvent, bool]:
        tenant = principal.tenant.tenant_id
        params = (
            new.id,
            tenant,
            new.channel_id,
            new.event_id,
            new.message_id,
            new.thread_id,
            new.sender,
            new.subject,
            new.text,
            new.received_at,
        )

        def work(c: SqlConnection) -> tuple[ChannelEvent, bool]:
            row = _one(_rows(c, _INSERT_EVENT, params))
            if row is not None:
                return _build(ChannelEvent, _EVENT_COLUMNS, row, tenant), True
            existing = _one(_rows(c, _GET_EVENT, (tenant, new.channel_id, new.event_id)))
            if existing is None:
                raise _corrupt()
            return _build(ChannelEvent, _EVENT_COLUMNS, existing, tenant), False

        result: tuple[ChannelEvent, bool] = self._run(principal, work)
        return result

    def list_events(
        self, principal: TenantPrincipal, channel_id: UUID, limit: int
    ) -> list[ChannelEvent]:
        tenant = principal.tenant.tenant_id

        def work(c: SqlConnection) -> list[ChannelEvent]:
            rows = _rows(c, _LIST_EVENTS, (tenant, channel_id, limit))
            return [_build(ChannelEvent, _EVENT_COLUMNS, r, tenant) for r in rows]

        listed: list[ChannelEvent] = self._run(principal, work)
        return listed

    def get_event(self, principal: TenantPrincipal, event_id: UUID) -> ChannelEvent | None:
        tenant = principal.tenant.tenant_id

        def work(c: SqlConnection) -> ChannelEvent | None:
            row = _one(_rows(c, _GET_EVENT_BY_ID, (tenant, event_id)))
            return _build(ChannelEvent, _EVENT_COLUMNS, row, tenant) if row else None

        found: ChannelEvent | None = self._run(principal, work)
        return found

    def pending_events(self, principal: TenantPrincipal, limit: int) -> list[ChannelEvent]:
        tenant = principal.tenant.tenant_id

        def work(c: SqlConnection) -> list[ChannelEvent]:
            rows = _rows(c, _PENDING, (tenant, limit))
            return [_build(ChannelEvent, _EVENT_COLUMNS, r, tenant) for r in rows]

        listed: list[ChannelEvent] = self._run(principal, work)
        return listed

    def mark_event(
        self,
        principal: TenantPrincipal,
        event_id: UUID,
        *,
        status: EventStatus,
        task_id: UUID | None,
        error_code: str | None,
        allowed_from: frozenset[EventStatus],
        retry_in_seconds: int | None = None,
        reset_attempts: bool = False,
    ) -> ChannelEvent | None:
        tenant = principal.tenant.tenant_id
        counts = 1 if status in (EventStatus.FAILED, EventStatus.DEAD) else 0
        params = (
            status.value,
            task_id,
            error_code,
            reset_attempts,
            counts,
            status is not EventStatus.FAILED,
            retry_in_seconds,
            retry_in_seconds,
            tenant,
            event_id,
            sorted(s.value for s in allowed_from),
        )

        def work(c: SqlConnection) -> ChannelEvent | None:
            row = _one(_rows(c, _MARK, params))
            return _build(ChannelEvent, _EVENT_COLUMNS, row, tenant) if row else None

        marked: ChannelEvent | None = self._run(principal, work)
        return marked

    def claim_pending(
        self,
        principal: TenantPrincipal,
        worker: str,
        limit: int,
        lease_seconds: int,
        owner: EventOwner = EventOwner.ROUTER,
        ignore_backoff: bool = False,
    ) -> list[ChannelEvent]:
        tenant = principal.tenant.tenant_id
        planner = sorted(PLANNER_PROVIDERS)

        def work(c: SqlConnection) -> list[ChannelEvent]:
            rows = _rows(
                c,
                _CLAIM,
                (
                    worker,
                    lease_seconds,
                    tenant,
                    tenant,
                    tenant,
                    planner,
                    owner is EventOwner.PLANNER,
                    ignore_backoff,
                    limit,
                ),
            )
            events = [_build(ChannelEvent, _EVENT_COLUMNS, r, tenant) for r in rows]
            return sorted(events, key=lambda e: (e.created_at, str(e.id)))

        claimed: list[ChannelEvent] = self._run(principal, work)
        return claimed

    def release_claims(
        self, principal: TenantPrincipal, worker: str, event_ids: list[UUID]
    ) -> None:
        tenant = principal.tenant.tenant_id

        def work(c: SqlConnection) -> None:
            c.exec_driver_sql(_RELEASE, (tenant, worker, event_ids))

        self._run(principal, work)

    def event_counts(self, principal: TenantPrincipal) -> dict[str, int]:
        tenant = principal.tenant.tenant_id

        def work(c: SqlConnection) -> dict[str, int]:
            return {str(r[0]): int(r[1]) for r in _rows(c, _COUNTS, (tenant,))}

        counts: dict[str, int] = self._run(principal, work)
        return counts

    def list_events_by_status(
        self, principal: TenantPrincipal, status: EventStatus, limit: int
    ) -> list[ChannelEvent]:
        tenant = principal.tenant.tenant_id

        def work(c: SqlConnection) -> list[ChannelEvent]:
            rows = _rows(c, _BY_STATUS, (tenant, status.value, limit))
            return [_build(ChannelEvent, _EVENT_COLUMNS, r, tenant) for r in rows]

        listed: list[ChannelEvent] = self._run(principal, work)
        return listed
