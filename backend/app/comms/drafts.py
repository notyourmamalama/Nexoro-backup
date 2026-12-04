# ruff: noqa: E501 - prose docstrings
"""The draft ledger: ONE logical provider draft per inbound email, recorded before and after the call.

Why it exists. A task's idempotency key makes the TASK unique per email; it cannot make the provider's
draft unique, and Agent Identity documents no idempotency key for creating a draft. Before this, a retry
of the same task (a crash after the provider answered, a lease that lapsed, a worker restart) would simply
ask the provider for a second draft, and the first draft's id was never stored anywhere.

How it works (``DraftJournal`` plugs into ``ToolExecutor`` for ``agentidentity.create_draft`` on a task
that carries an inbound event):

1. BEFORE the provider is asked, a ledger row is written (``creating``). ``UNIQUE (tenant, event)``
   admits one; every other attempt finds it.
2. A confirmed answer stores the provider's draft id (``created``). A later run of the same email never
   calls the provider again: it gets the stored reference back.
3. A failure that PROVABLY happened before the provider created anything (an HTTP rejection, a refused
   connection) marks the row ``failed``: the only state a later attempt may retry from.
4. Anything else (a timeout, a reset, a 5xx, an unreadable answer, a crash between the answer and the
   write) leaves the outcome UNKNOWN (``uncertain``, or a row still ``creating``). It is NEVER retried
   automatically: the call is refused with a fixed code until a person reconciles it against the
   mailbox (``reconcile``, a read-only provider lookup) or decides otherwise.

The recipient and the reply reference are not the model's to choose: they are fixed from the stored
email (its sender and provider message id), and the mailbox must be the email's own channel. Nothing
here sends; there is no send path in this module."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parseaddr
from enum import StrEnum
from threading import Lock
from typing import Any, Literal, Protocol
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from app.comms.models import ChannelEvent
from app.comms.repository import ChannelRepository
from app.connectors.agentidentity import DraftClaim
from app.connectors.executor import JournalOpening
from app.core.security.contracts import TenantPrincipal
from app.skills.errors import ConflictError
from app.tasks.models import Task

logger = logging.getLogger("nexoro.drafts")

SCHEMA_FOLDER = "drafts"  # what a stored reference reports: it is always a draft


class DraftState(StrEnum):
    CREATING = "creating"  # written before the provider is asked; stuck here = outcome unknown
    CREATED = "created"  # the provider confirmed and its draft id is stored
    FAILED = "failed"  # provably NOT created: the one state a retry may start from
    UNCERTAIN = "uncertain"  # the provider may have created it: never retried automatically


class DraftRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    tenant_id: UUID
    event_id: UUID
    channel_id: UUID
    task_id: UUID
    agent_id: UUID
    state: DraftState
    provider_draft_id: str | None = None
    thread_id: str | None = None
    error_code: str | None = None
    source: Literal["created", "reconciled"] = "created"
    created_at: datetime
    updated_at: datetime


class DraftLedger(Protocol):
    def begin(
        self,
        principal: TenantPrincipal,
        *,
        event_id: UUID,
        channel_id: UUID,
        task_id: UUID,
        agent_id: UUID,
    ) -> tuple[DraftRecord, bool]:
        """(the row, proceed). Writes ``creating`` when there is none; a ``failed`` row is atomically
        taken over; anything else is returned untouched with ``proceed`` False."""
        ...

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
        """Close the attempt ``task_id`` holds (``creating`` only); None if it no longer holds it."""
        ...

    def dispatch(
        self, principal: TenantPrincipal, event_id: UUID, operation_id: UUID, task_id: UUID
    ) -> bool:
        """The ONE-SHOT permission to send the provider request: atomically ``creating`` -> ``uncertain``
        (committed) for exactly this operation and task, with no provider draft recorded. True for the
        single caller that wins it; False for anyone else, forever. From here until the answer is
        recorded the outcome is, truthfully, unknown."""
        ...

    def get(self, principal: TenantPrincipal, event_id: UUID) -> DraftRecord | None: ...

    def list_unresolved(self, principal: TenantPrincipal, limit: int) -> list[DraftRecord]:
        """This tenant's rows whose outcome is unknown (``creating`` or ``uncertain``), oldest first."""
        ...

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
        """Record an EXISTING provider draft for the event (from nothing, ``creating``, ``uncertain`` or
        ``failed``); None when a draft is already recorded. Never calls the provider."""
        ...


class InMemoryDraftLedger:
    def __init__(self, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._clock = clock
        self._lock = Lock()
        self._rows: dict[tuple[UUID, UUID], DraftRecord] = {}

    def _put(self, tenant: UUID, record: DraftRecord) -> DraftRecord:
        self._rows[(tenant, record.event_id)] = record
        return record

    def begin(
        self,
        principal: TenantPrincipal,
        *,
        event_id: UUID,
        channel_id: UUID,
        task_id: UUID,
        agent_id: UUID,
    ) -> tuple[DraftRecord, bool]:
        tenant, now = principal.tenant.tenant_id, self._clock()
        with self._lock:
            current = self._rows.get((tenant, event_id))
            if current is None:
                fresh = DraftRecord(
                    id=uuid4(), tenant_id=tenant, event_id=event_id, channel_id=channel_id,
                    task_id=task_id, agent_id=agent_id, state=DraftState.CREATING,
                    created_at=now, updated_at=now,
                )  # fmt: skip
                return self._put(tenant, fresh), True
            if current.state is DraftState.FAILED:
                taken = current.model_copy(
                    update={
                        "state": DraftState.CREATING, "task_id": task_id, "agent_id": agent_id,
                        "error_code": None, "updated_at": now,
                    }
                )  # fmt: skip
                return self._put(tenant, taken), True
            return current, False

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
        with self._lock:
            current = self._rows.get((tenant, event_id))
            if (
                current is None
                or current.state not in (DraftState.CREATING, DraftState.UNCERTAIN)
                or current.task_id != task_id
            ):
                return None
            if state is DraftState.CREATED and any(
                r.provider_draft_id == provider_draft_id and r.event_id != event_id
                for (t, _), r in self._rows.items()
                if t == tenant
            ):
                return None  # one provider draft belongs to at most one event
            done = current.model_copy(
                update={
                    "state": state, "provider_draft_id": provider_draft_id, "thread_id": thread_id,
                    "error_code": error_code, "updated_at": self._clock(),
                }
            )  # fmt: skip
            return self._put(tenant, done)

    def dispatch(
        self, principal: TenantPrincipal, event_id: UUID, operation_id: UUID, task_id: UUID
    ) -> bool:
        tenant = principal.tenant.tenant_id
        with self._lock:
            current = self._rows.get((tenant, event_id))
            if (
                current is None
                or current.id != operation_id
                or current.task_id != task_id
                or current.state is not DraftState.CREATING
                or current.provider_draft_id is not None
            ):
                return False
            spent = {
                "state": DraftState.UNCERTAIN,
                "error_code": "dispatched",
                "updated_at": self._clock(),
            }
            self._put(tenant, current.model_copy(update=spent))
            return True

    def get(self, principal: TenantPrincipal, event_id: UUID) -> DraftRecord | None:
        return self._rows.get((principal.tenant.tenant_id, event_id))

    def list_unresolved(self, principal: TenantPrincipal, limit: int) -> list[DraftRecord]:
        open_states = (DraftState.CREATING, DraftState.UNCERTAIN)
        with self._lock:
            found = [
                r
                for r in self._rows.values()
                if r.tenant_id == principal.tenant.tenant_id and r.state in open_states
            ]
        return sorted(found, key=lambda r: r.created_at)[:limit]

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
        tenant, now = principal.tenant.tenant_id, self._clock()
        with self._lock:
            current = self._rows.get((tenant, event_id))
            if current is not None and current.state is DraftState.CREATED:
                return None
            if any(
                r.provider_draft_id == provider_draft_id
                for (t, _), r in self._rows.items()
                if t == tenant
            ):
                return None
            base = current or DraftRecord(
                id=uuid4(), tenant_id=tenant, event_id=event_id, channel_id=channel_id,
                task_id=task_id, agent_id=agent_id, state=DraftState.CREATING,
                created_at=now, updated_at=now,
            )  # fmt: skip
            done = base.model_copy(
                update={
                    "state": DraftState.CREATED, "provider_draft_id": provider_draft_id,
                    "thread_id": thread_id, "error_code": None, "source": "reconciled",
                    "task_id": task_id, "agent_id": agent_id, "updated_at": now,
                }
            )  # fmt: skip
            return self._put(tenant, done)


# ---------------------------------------------------------------- the executor's journal


Opening = JournalOpening  # what the executor does with a journaled call


def inbound_event_id(task: Task | None) -> UUID | None:
    """The inbound email a task was made for (``input.inbound.event_id``), if it names one."""
    inbound = task.input.get("inbound") if task is not None else None
    raw = inbound.get("event_id") if isinstance(inbound, dict) else None
    try:
        return UUID(raw) if isinstance(raw, str) else None
    except ValueError:
        return None


def sender_address(event: ChannelEvent) -> str | None:
    address = parseaddr(event.sender)[1]
    return address if "@" in address and " " not in address and len(address) <= 254 else None


class DraftJournal:
    """Implements the executor's ``ToolJournal`` for the draft tool (see the module docstring)."""

    def __init__(self, channels: ChannelRepository, ledger: DraftLedger) -> None:
        self._channels = channels
        self._ledger = ledger

    def open(
        self, principal: TenantPrincipal, task: Task, agent_id: UUID, args: dict[str, Any]
    ) -> Opening:
        event_id = inbound_event_id(task)
        event = self._channels.get_event(principal, event_id) if event_id else None
        channel = self._channels.get_channel(principal, event.channel_id) if event else None
        if event is None or channel is None or channel.external_id != args.get("inbox_id"):
            return Opening(
                "refuse", code="draft_event_mismatch"
            )  # another tenant's, or another mailbox
        recipient = sender_address(event)
        if recipient is None:
            return Opening("refuse", code="draft_sender_invalid")
        record, proceed = self._ledger.begin(
            principal, event_id=event.id, channel_id=channel.id, task_id=task.id, agent_id=agent_id
        )
        if proceed:  # the recipient and the reply target are the email's, never the model's
            claim = DraftClaim(
                principal=principal, operation_id=record.id, task_id=task.id, event_id=event.id,
                channel_id=channel.id, inbox_id=channel.external_id,
            )  # fmt: skip
            return Opening(
                "call", args={**args, "to": [recipient], "reply_to": event.message_id}, claim=claim
            )
        if record.state is DraftState.CREATED and record.provider_draft_id:
            return Opening(
                "replay",
                output={
                    "message_id": record.provider_draft_id,
                    "thread_id": record.thread_id or event.thread_id,
                    "status": "draft",
                    "folder": SCHEMA_FOLDER,
                },
            )
        return Opening(
            "refuse", code="draft_outcome_uncertain"
        )  # creating or uncertain: never guessed

    def done(self, principal: TenantPrincipal, task: Task, output: dict[str, Any]) -> bool:
        """True only when the provider's draft id is now stored in the ledger as ``created``."""
        event_id = inbound_event_id(task)
        message = output.get("message_id")
        thread = output.get("thread_id")
        if event_id is None or not isinstance(message, str):
            return False
        stored = self._ledger.finish(
            principal, event_id, task.id, state=DraftState.CREATED, provider_draft_id=message,
            thread_id=thread if isinstance(thread, str) else None,
        )  # fmt: skip
        return stored is not None and stored.provider_draft_id == message

    def failed(self, principal: TenantPrincipal, task: Task, code: str, *, definite: bool) -> None:
        event_id = inbound_event_id(task)
        if event_id is None:
            return
        self._ledger.finish(
            principal, event_id, task.id,
            state=DraftState.FAILED if definite else DraftState.UNCERTAIN, error_code=code[:60],
        )  # fmt: skip


class LedgerDraftGate:
    """What ``AgentIdentityProvider`` asks, immediately before it would create a draft: is there a row
    for exactly this operation, committed, still ``creating``, with no provider draft yet? It READS the
    row (a fresh transaction in PostgreSQL, so an uncommitted or rolled-back claim cannot satisfy it)
    and compares tenant, operation, email, channel, mailbox and task, then SPENDS the claim with a
    committed ``creating`` -> ``uncertain`` compare-and-set: one operation sends ONE provider request.
    Any doubt is a refusal."""

    def __init__(self, channels: ChannelRepository, ledger: DraftLedger) -> None:
        self._channels = channels
        self._ledger = ledger

    def authorize(self, claim: DraftClaim) -> bool:
        principal = claim.principal
        row = self._ledger.get(principal, claim.event_id)
        if (
            row is None
            or row.id != claim.operation_id
            or row.tenant_id != principal.tenant.tenant_id
            or row.event_id != claim.event_id
            or row.channel_id != claim.channel_id
            or row.task_id != claim.task_id
            or row.state is not DraftState.CREATING
            or row.provider_draft_id is not None
        ):
            return False
        event = self._channels.get_event(principal, claim.event_id)
        channel = self._channels.get_channel(principal, claim.channel_id)
        if not (
            event is not None
            and channel is not None
            and event.channel_id == channel.id
            and channel.external_id == claim.inbox_id
        ):
            return False
        # the claim is spent HERE, committed, before the request exists: one caller wins, ever
        return self._ledger.dispatch(principal, claim.event_id, claim.operation_id, claim.task_id)


# ---------------------------------------------------------------- reconciliation (read-only lookup)

WINDOW = timedelta(seconds=120)  # how far a draft's provider timestamp may sit from the execution's


@dataclass(frozen=True, slots=True)
class ProviderDraft:
    """What a read-only mailbox lookup says about one outbound draft (ids and times only)."""

    id: str
    thread_id: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class Reconciliation:
    outcome: Literal[
        "recorded", "candidate", "already_recorded", "ambiguous", "not_found", "refused"
    ]
    provider_draft_id: str | None = None
    reason: str | None = None


def reconcile(
    ledger: DraftLedger,
    channels: ChannelRepository,
    principal: TenantPrincipal,
    *,
    event_id: UUID,
    mailbox_drafts: list[ProviderDraft],
    task: Task,
    evidence_at: datetime,
    confirm: str | None = None,
) -> Reconciliation:
    """Decide, from a read-only list of the mailbox's drafts, whether the draft a past attempt may have
    created can be PROVEN to belong to this email. It is recorded only when ALL hold: the event is this
    tenant's; no draft is recorded yet; exactly ONE draft sits in the email's own provider thread; its
    provider timestamp is within ``WINDOW`` of ``evidence_at`` (when Nexoro's execution of the attempt
    ran); and the caller CONFIRMS that exact draft id. Recipient and subject are never used. Without the
    confirmation the single candidate is only reported. Anything else changes nothing."""
    event = channels.get_event(principal, event_id)
    if event is None or task.input.get("inbound", {}).get("event_id") != str(event_id):
        return Reconciliation("refused", reason="event_or_task_mismatch")
    existing = ledger.get(principal, event_id)
    if existing is not None and existing.state is DraftState.CREATED:
        return Reconciliation("already_recorded", existing.provider_draft_id)
    if task.agent_id is None:
        return Reconciliation("refused", reason="no_executing_agent")
    near = [
        d
        for d in mailbox_drafts
        if d.thread_id == event.thread_id and abs(d.created_at - evidence_at) <= WINDOW
    ]
    if not near:
        return Reconciliation("not_found")
    if len(near) > 1:
        return Reconciliation("ambiguous", reason="several_drafts_in_thread")
    [only] = near
    if confirm != only.id:
        return Reconciliation("candidate", only.id)
    try:
        recorded = ledger.record_reconciled(
            principal, event_id=event.id, channel_id=event.channel_id, task_id=task.id,
            agent_id=task.agent_id, provider_draft_id=only.id, thread_id=only.thread_id,
        )  # fmt: skip
    except ConflictError:
        recorded = None
    if recorded is None:
        return Reconciliation("refused", reason="draft_already_assigned")
    return Reconciliation("recorded", only.id)
