# ruff: noqa: E501 - prose docstrings
"""Channel, assignment and inbound-event storage. Every call is scoped to the principal's tenant."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from threading import Lock
from typing import Protocol
from uuid import UUID, uuid4

from app.comms.models import (
    CALL_RANK,
    Assignment,
    CallEvent,
    CallSession,
    Channel,
    ChannelEvent,
    ChannelKind,
    ChannelStatus,
    EventOwner,
    EventStatus,
    NewChannel,
    NewChannelEvent,
    NumberState,
    PhoneNumber,
    event_owner,
)
from app.core.security.contracts import TenantNotFoundError, TenantPrincipal
from app.skills.errors import ConflictError


class ChannelRepository(Protocol):
    def require_mailboxes(self, principal: TenantPrincipal) -> None:
        """EntitlementError when the client's plan has no mailboxes. Asked BEFORE a provider is paid."""
        ...

    def insert_channel(self, principal: TenantPrincipal, new: NewChannel) -> Channel:
        """ConflictError if the provider inbox is already registered. The connection must be this
        tenant's."""
        ...

    def get_channel(self, principal: TenantPrincipal, channel_id: UUID) -> Channel | None: ...

    def list_channels(self, principal: TenantPrincipal) -> list[Channel]: ...

    def find_by_external(
        self, principal: TenantPrincipal, connection_id: UUID, external_id: str
    ) -> Channel | None: ...

    def find_by_identity(
        self, principal: TenantPrincipal, provider: str, external_id: str
    ) -> Channel | None:
        """The tenant's channel for this provider identity, on whatever connection it is."""
        ...

    def relink_channel(
        self,
        principal: TenantPrincipal,
        channel_id: UUID,
        old_connection_id: UUID,
        connection_id: UUID,
    ) -> Channel | None:
        """Move an ACTIVE channel off the REVOKED ``old_connection_id``, removing every assignment.
        None when it may not move. PostgreSQL checks everything itself (``rl1_0001``)."""
        ...

    def deactivate_channel(
        self, principal: TenantPrincipal, channel_id: UUID
    ) -> Channel | None: ...

    def assign(
        self, principal: TenantPrincipal, channel_id: UUID, agent_id: UUID, can_send: bool
    ) -> Assignment:
        """ConflictError if the agent is already assigned. Channel and agent must be this tenant's
        (TenantNotFoundError otherwise)."""
        ...

    def set_can_send(
        self, principal: TenantPrincipal, channel_id: UUID, agent_id: UUID, can_send: bool
    ) -> Assignment | None: ...

    def unassign(self, principal: TenantPrincipal, channel_id: UUID, agent_id: UUID) -> bool: ...

    def list_assignments(
        self,
        principal: TenantPrincipal,
        *,
        channel_id: UUID | None = None,
        agent_id: UUID | None = None,
    ) -> list[Assignment]: ...

    def insert_event(
        self, principal: TenantPrincipal, new: NewChannelEvent
    ) -> tuple[ChannelEvent, bool]:
        """(the event, created). A repeated provider event id returns the stored one and False."""
        ...

    def list_events(
        self, principal: TenantPrincipal, channel_id: UUID, limit: int
    ) -> list[ChannelEvent]: ...

    def get_event(self, principal: TenantPrincipal, event_id: UUID) -> ChannelEvent | None: ...

    def pending_events(self, principal: TenantPrincipal, limit: int) -> list[ChannelEvent]:
        """Read-only: ``received`` or ``failed`` events, oldest first (no claim, no backoff filter)."""
        ...

    def claim_pending(
        self,
        principal: TenantPrincipal,
        worker: str,
        limit: int,
        lease_seconds: int,
        owner: EventOwner = EventOwner.ROUTER,
        ignore_backoff: bool = False,
    ) -> list[ChannelEvent]:
        """Atomically lease up to ``limit`` ELIGIBLE events of the channels ``owner`` owns to ``worker``:
        ``received`` or ``failed``, past their ``next_attempt_at`` (unless ``ignore_backoff``: a person
        asked now), and not held by an unexpired lease. Two workers never get the same event; a crashed
        worker's events become eligible again when its lease lapses. Another owner's events are never leased."""
        ...

    def release_claims(
        self, principal: TenantPrincipal, worker: str, event_ids: list[UUID]
    ) -> None:
        """Give back leases this worker still holds (graceful shutdown); nothing else changes."""
        ...

    def event_counts(self, principal: TenantPrincipal) -> dict[str, int]:
        """Events per status for the tenant (statuses with none are absent)."""
        ...

    def list_events_by_status(
        self, principal: TenantPrincipal, status: EventStatus, limit: int
    ) -> list[ChannelEvent]: ...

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
        """Compare-and-set on the current status: None when the event is gone, another tenant's, or
        has already moved to a state not in ``allowed_from``. A failure counts an attempt and, with
        ``retry_in_seconds``, schedules the next try. Any mark releases the lease."""
        ...

    # ------------------------------------------------------------------ calls and numbers

    def merge_call(
        self, principal: TenantPrincipal, channel_id: UUID, event: CallEvent
    ) -> CallSession:
        """Create or update the ONE record of this call. Safe to repeat and order independent."""
        ...

    def get_call(
        self, principal: TenantPrincipal, channel_id: UUID, call_id: str
    ) -> CallSession | None: ...

    def list_calls(self, principal: TenantPrincipal, limit: int) -> list[CallSession]: ...

    def set_call_task(self, principal: TenantPrincipal, session_id: UUID, task_id: UUID) -> None:
        """Only while the record has no task: the first one stays."""
        ...

    def insert_number(
        self, principal: TenantPrincipal, agent_id: UUID, org_connection_id: UUID, identity_id: str
    ) -> PhoneNumber:
        """ConflictError if the agent already holds (or may hold) a number."""
        ...

    def get_number(self, principal: TenantPrincipal, number_id: UUID) -> PhoneNumber | None: ...

    def update_number(self, principal: TenantPrincipal, number: PhoneNumber) -> PhoneNumber:
        """Store the changeable fields. ConflictError if the new agent already has a number."""
        ...


_GONE = (NumberState.FAILED, NumberState.RELEASED)


def _retired_voice(channel: Channel) -> bool:
    """A deactivated voice channel no longer holds its number (the same rule as the database)."""
    return channel.kind is ChannelKind.VOICE and channel.status is ChannelStatus.DEACTIVATED


class InMemoryChannelRepository:
    def __init__(self, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._clock = clock
        self._lock = Lock()
        self._channels: dict[tuple[UUID, UUID], Channel] = {}
        self._assignments: dict[tuple[UUID, UUID, UUID], Assignment] = {}
        self._events: dict[tuple[UUID, UUID, str], ChannelEvent] = {}
        self._calls: dict[tuple[UUID, UUID, str], CallSession] = {}
        self._numbers: dict[tuple[UUID, UUID], PhoneNumber] = {}

    def merge_call(
        self, principal: TenantPrincipal, channel_id: UUID, event: CallEvent
    ) -> CallSession:
        key = (principal.tenant.tenant_id, channel_id, event.message_id)
        now = self._clock()
        with self._lock:
            old = self._calls.get(key)
            if old is None:
                new = CallSession(
                    id=uuid4(), tenant_id=key[0], channel_id=channel_id, call_id=key[2],
                    caller=event.sender, status=event.status, hangup_reason=event.hangup_reason,
                    duration_seconds=event.duration_seconds, has_voicemail=event.has_voicemail,
                    has_recording=event.has_recording, created_at=now, updated_at=now,
                )  # fmt: skip
            else:
                new = old.model_copy(
                    update={
                        "caller": old.caller or event.sender,
                        "status": max(old.status, event.status, key=CALL_RANK.__getitem__),
                        "hangup_reason": old.hangup_reason or event.hangup_reason,
                        "duration_seconds": old.duration_seconds
                        if old.duration_seconds is not None
                        else event.duration_seconds,
                        "has_voicemail": old.has_voicemail or event.has_voicemail,
                        "has_recording": old.has_recording or event.has_recording,
                        "updated_at": now,
                    }
                )
            self._calls[key] = new
            return new

    def get_call(
        self, principal: TenantPrincipal, channel_id: UUID, call_id: str
    ) -> CallSession | None:
        return self._calls.get((principal.tenant.tenant_id, channel_id, call_id))

    def list_calls(self, principal: TenantPrincipal, limit: int) -> list[CallSession]:
        mine = [c for c in self._calls.values() if c.tenant_id == principal.tenant.tenant_id]
        return sorted(mine, key=lambda c: c.created_at, reverse=True)[:limit]

    def set_call_task(self, principal: TenantPrincipal, session_id: UUID, task_id: UUID) -> None:
        with self._lock:
            for key, call in self._calls.items():
                if key[0] == principal.tenant.tenant_id and call.id == session_id:
                    if call.task_id is None:
                        self._calls[key] = call.model_copy(update={"task_id": task_id})

    def _holds(self, tenant: UUID, agent_id: UUID, other_than: UUID | None) -> bool:
        return any(
            n.tenant_id == tenant and n.agent_id == agent_id and n.id != other_than
            and n.state not in _GONE
            for n in self._numbers.values()
        )  # fmt: skip

    def insert_number(
        self, principal: TenantPrincipal, agent_id: UUID, org_connection_id: UUID, identity_id: str
    ) -> PhoneNumber:
        tenant, now = principal.tenant.tenant_id, self._clock()
        with self._lock:
            if self._holds(tenant, agent_id, None):
                raise ConflictError
            number = PhoneNumber(
                id=uuid4(), tenant_id=tenant, agent_id=agent_id,
                org_connection_id=org_connection_id, identity_id=identity_id,
                created_by=principal.user_id, created_at=now, updated_at=now,
            )  # fmt: skip
            self._numbers[(tenant, number.id)] = number
            return number

    def get_number(self, principal: TenantPrincipal, number_id: UUID) -> PhoneNumber | None:
        return self._numbers.get((principal.tenant.tenant_id, number_id))

    def update_number(self, principal: TenantPrincipal, number: PhoneNumber) -> PhoneNumber:
        tenant = principal.tenant.tenant_id
        with self._lock:
            if (tenant, number.id) not in self._numbers:
                raise TenantNotFoundError
            if number.state not in _GONE and self._holds(tenant, number.agent_id, number.id):
                raise ConflictError
            stored = number.model_copy(update={"updated_at": self._clock()})
            self._numbers[(tenant, number.id)] = stored
            return stored

    def require_mailboxes(self, principal: TenantPrincipal) -> None:
        return None  # shortcut: the in-memory store has no plan; the PostgreSQL one enforces it

    def insert_channel(self, principal: TenantPrincipal, new: NewChannel) -> Channel:
        tenant = principal.tenant.tenant_id
        with self._lock:
            if any(
                c.tenant_id == tenant
                and (c.provider, c.external_id) == (new.provider, new.external_id)
                and not _retired_voice(c)
                for c in self._channels.values()
            ):
                raise ConflictError
            channel = Channel(
                id=new.id,
                tenant_id=tenant,
                connection_id=new.connection_id,
                kind=new.kind,
                provider=new.provider,
                external_id=new.external_id,
                address=new.address,
                shared=new.shared,
                status=ChannelStatus.ACTIVE,
                created_by=principal.user_id,
                created_at=self._clock(),
            )
            self._channels[(tenant, new.id)] = channel
            return channel

    def get_channel(self, principal: TenantPrincipal, channel_id: UUID) -> Channel | None:
        return self._channels.get((principal.tenant.tenant_id, channel_id))

    def list_channels(self, principal: TenantPrincipal) -> list[Channel]:
        tenant = principal.tenant.tenant_id
        rows = [c for c in self._channels.values() if c.tenant_id == tenant]
        return sorted(rows, key=lambda c: (c.created_at, str(c.id)))

    def find_by_external(
        self, principal: TenantPrincipal, connection_id: UUID, external_id: str
    ) -> Channel | None:
        tenant = principal.tenant.tenant_id
        return next(
            (
                c
                for c in self._channels.values()
                if c.tenant_id == tenant
                and c.connection_id == connection_id
                and c.external_id == external_id
                and not _retired_voice(c)
            ),
            None,
        )

    def find_by_identity(
        self, principal: TenantPrincipal, provider: str, external_id: str
    ) -> Channel | None:
        tenant = principal.tenant.tenant_id
        return next(
            (
                c
                for c in self._channels.values()
                if c.tenant_id == tenant
                and (c.provider, c.external_id) == (provider, external_id)
                and not _retired_voice(c)
            ),
            None,
        )

    def relink_channel(
        self,
        principal: TenantPrincipal,
        channel_id: UUID,
        old_connection_id: UUID,
        connection_id: UUID,
    ) -> Channel | None:
        tenant = principal.tenant.tenant_id
        with self._lock:
            current = self._channels.get((tenant, channel_id))
            if (
                current is None
                or current.status is not ChannelStatus.ACTIVE
                or current.connection_id != old_connection_id
            ):
                return None
            moved = current.model_copy(update={"connection_id": connection_id})
            self._channels[(tenant, channel_id)] = moved
            for key in [k for k in self._assignments if k[:2] == (tenant, channel_id)]:
                del self._assignments[key]
            return moved

    def deactivate_channel(self, principal: TenantPrincipal, channel_id: UUID) -> Channel | None:
        key = (principal.tenant.tenant_id, channel_id)
        with self._lock:
            current = self._channels.get(key)
            if current is None:
                return None
            changed = current.model_copy(update={"status": ChannelStatus.DEACTIVATED})
            self._channels[key] = changed
            return changed

    def assign(
        self, principal: TenantPrincipal, channel_id: UUID, agent_id: UUID, can_send: bool
    ) -> Assignment:
        tenant = principal.tenant.tenant_id
        with self._lock:
            from app.core.security.contracts import TenantNotFoundError

            if (tenant, channel_id) not in self._channels:
                raise TenantNotFoundError
            key = (tenant, channel_id, agent_id)
            if key in self._assignments:
                raise ConflictError
            row = Assignment(
                channel_id=channel_id,
                agent_id=agent_id,
                tenant_id=tenant,
                can_send=can_send,
                granted_by=principal.user_id,
                created_at=self._clock(),
            )
            self._assignments[key] = row
            return row

    def set_can_send(
        self, principal: TenantPrincipal, channel_id: UUID, agent_id: UUID, can_send: bool
    ) -> Assignment | None:
        key = (principal.tenant.tenant_id, channel_id, agent_id)
        with self._lock:
            current = self._assignments.get(key)
            if current is None:
                return None
            changed = current.model_copy(update={"can_send": can_send})
            self._assignments[key] = changed
            return changed

    def unassign(self, principal: TenantPrincipal, channel_id: UUID, agent_id: UUID) -> bool:
        with self._lock:
            return (
                self._assignments.pop((principal.tenant.tenant_id, channel_id, agent_id), None)
                is not None
            )

    def list_assignments(
        self,
        principal: TenantPrincipal,
        *,
        channel_id: UUID | None = None,
        agent_id: UUID | None = None,
    ) -> list[Assignment]:
        tenant = principal.tenant.tenant_id
        rows = [
            a
            for a in self._assignments.values()
            if a.tenant_id == tenant
            and (channel_id is None or a.channel_id == channel_id)
            and (agent_id is None or a.agent_id == agent_id)
        ]
        return sorted(rows, key=lambda a: (a.created_at, str(a.agent_id)))

    def insert_event(
        self, principal: TenantPrincipal, new: NewChannelEvent
    ) -> tuple[ChannelEvent, bool]:
        tenant = principal.tenant.tenant_id
        key = (tenant, new.channel_id, new.event_id)
        with self._lock:
            if (tenant, new.channel_id) not in self._channels:
                raise ConflictError  # not this tenant's channel
            if key in self._events:
                return self._events[key], False
            event = ChannelEvent(
                id=new.id,
                tenant_id=tenant,
                channel_id=new.channel_id,
                event_id=new.event_id,
                message_id=new.message_id,
                thread_id=new.thread_id,
                sender=new.sender,
                subject=new.subject,
                text=new.text,
                received_at=new.received_at,
                created_at=self._clock(),
            )
            self._events[key] = event
            return event, True

    def list_events(
        self, principal: TenantPrincipal, channel_id: UUID, limit: int
    ) -> list[ChannelEvent]:
        tenant = principal.tenant.tenant_id
        rows = [
            e for e in self._events.values() if e.tenant_id == tenant and e.channel_id == channel_id
        ]
        return sorted(rows, key=lambda e: (e.received_at, str(e.id)), reverse=True)[:limit]

    def get_event(self, principal: TenantPrincipal, event_id: UUID) -> ChannelEvent | None:
        tenant = principal.tenant.tenant_id
        return next(
            (e for e in self._events.values() if e.tenant_id == tenant and e.id == event_id), None
        )

    def pending_events(self, principal: TenantPrincipal, limit: int) -> list[ChannelEvent]:
        tenant = principal.tenant.tenant_id
        rows = [
            e
            for e in self._events.values()
            if e.tenant_id == tenant and e.status in (EventStatus.RECEIVED, EventStatus.FAILED)
        ]
        return sorted(rows, key=lambda e: (e.created_at, str(e.id)))[:limit]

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
        now = self._clock()
        with self._lock:
            for key, current in self._events.items():
                if current.tenant_id == tenant and current.id == event_id:
                    if current.status not in allowed_from:
                        return None
                    final = status is not EventStatus.FAILED
                    counts = status in (EventStatus.FAILED, EventStatus.DEAD)
                    changed = current.model_copy(
                        update={
                            "status": status,
                            "task_id": task_id,
                            "error_code": error_code,
                            "attempts": 0
                            if reset_attempts
                            else current.attempts + (1 if counts else 0),
                            "processed_at": now if final else current.processed_at,
                            "next_attempt_at": now + timedelta(seconds=retry_in_seconds)
                            if retry_in_seconds is not None
                            else None,
                            "claimed_by": None,
                            "claim_expires_at": None,
                        }
                    )
                    self._events[key] = changed
                    return changed
        return None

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
        now = self._clock()
        with self._lock:
            owned = {
                c.id
                for c in self._channels.values()
                if c.tenant_id == tenant and event_owner(c.provider) is owner
            }
            eligible = sorted(
                (
                    (key, e)
                    for key, e in self._events.items()
                    if e.tenant_id == tenant
                    and e.channel_id in owned
                    and e.status in (EventStatus.RECEIVED, EventStatus.FAILED)
                    and (ignore_backoff or e.next_attempt_at is None or e.next_attempt_at <= now)
                    and (e.claim_expires_at is None or e.claim_expires_at <= now)
                ),
                key=lambda pair: (pair[1].created_at, str(pair[1].id)),
            )[:limit]
            claimed = []
            for key, e in eligible:
                leased = e.model_copy(
                    update={
                        "claimed_by": worker,
                        "claim_expires_at": now + timedelta(seconds=lease_seconds),
                    }
                )
                self._events[key] = leased
                claimed.append(leased)
            return claimed

    def release_claims(
        self, principal: TenantPrincipal, worker: str, event_ids: list[UUID]
    ) -> None:
        tenant = principal.tenant.tenant_id
        with self._lock:
            for key, e in list(self._events.items()):
                if e.tenant_id == tenant and e.id in event_ids and e.claimed_by == worker:
                    self._events[key] = e.model_copy(
                        update={"claimed_by": None, "claim_expires_at": None}
                    )

    def event_counts(self, principal: TenantPrincipal) -> dict[str, int]:
        tenant = principal.tenant.tenant_id
        out: dict[str, int] = {}
        for e in self._events.values():
            if e.tenant_id == tenant:
                out[e.status.value] = out.get(e.status.value, 0) + 1
        return out

    def list_events_by_status(
        self, principal: TenantPrincipal, status: EventStatus, limit: int
    ) -> list[ChannelEvent]:
        tenant = principal.tenant.tenant_id
        rows = [e for e in self._events.values() if e.tenant_id == tenant and e.status is status]
        return sorted(rows, key=lambda e: (e.created_at, str(e.id)))[:limit]
