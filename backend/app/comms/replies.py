# ruff: noqa: E501 - prose docstrings
"""Proposed replies: human review, one exact approval, one separate send task.

Flow (every step is idempotent and tenant-scoped):

1. An inbound-email task completes; its text is the agent's PROPOSED reply. ``ReplyService.collect``
   (the platform, acting as the tenant's ``ServicePrincipal``; never the agent or the model) turns it
   into a reviewable ``ReplyProposal``: the recipient (parsed from the original sender), the subject,
   the body and the sending inbox are fixed, immutable columns, and a digest binds them.
2. In the same step the platform creates a SEPARATE send task whose scope is exactly the one send
   tool, with ONE tool-call step carrying that exact payload, and asks the EXISTING approval gate for
   approval of that exact call (``approval_digest``: tool, agent, connection, task and payload,
   including the inbox the channel guard will resolve). The task runs through the normal runner and
   executor: it pauses at the gate and cannot send.
3. A human OWNER reviews the complete message and approves or rejects it (the existing approval rule:
   a human owner of the same tenant, never the requester, for the exact digest they were shown). The
   approval is the existing gate's own: single use, expiring, revocable. Nothing the agent, a model, a
   webhook, a worker or the service identity holds can decide it (the roles refuse them).
4. The executor re-checks everything at send time (agent enabled and active, connection grant, skill,
   task scope, channel assignment and send permission, the approval) and the outcome is recorded on
   the proposal by ``sync`` (``sent`` with the provider message id, or ``failed`` with a fixed code).

An edit, or the renewal of a lapsed approval, is ``revise``: a NEW immutable proposal (own send task, own
content hash, own approval) chained to the old one, whose approval is rejected or revoked first and whose
expired approval is never revived. ``sent`` means the provider ACCEPTED the message, not that it arrived.

Any change to the payload changes the digest, so an old approval authorizes nothing else. One
proposal per originating task and one send task per proposal (idempotency keys), so retries, concurrent
requests and crashes cannot send twice; a crash after the provider call needs a NEW approval to retry,
never an automatic resend."""

import re
from collections.abc import Callable
from datetime import UTC, datetime
from email.utils import parseaddr
from enum import StrEnum
from threading import Lock
from typing import Protocol
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, ConfigDict

from app import telemetry
from app.agents.models import AgentLifecycle
from app.agents.repository import AgentRepository
from app.agents.service import MANAGE_ROLES
from app.comms.models import ChannelStatus
from app.comms.repository import ChannelRepository
from app.connectors.executor import approval_digest
from app.connectors.models import ConnectionStatus
from app.connectors.provider import ToolRegistry
from app.connectors.repository import ConnectorRepository
from app.core.security.contracts import (
    PermissionDeniedError,
    TenantNotFoundError,
    TenantPrincipal,
    TenantRole,
)
from app.core.security.service_identity import ServicePrincipal
from app.skills.errors import ConflictError
from app.skills.repository import SkillRepository
from app.tasks.models import ApprovalDecision, ApprovalStatus, StepCreate, TaskStatus
from app.tasks.repository import NewApproval, TaskRepository
from app.tasks.service import TaskService

# the one send tool per channel provider; the payload shape (to, subject, text) is the same
SEND_TOOLS = {
    "agentmail": "agentmail.send_message",
    "gmail": "gmail.send_message",
    "agentidentity": "agentidentity.send_message",
}
SEND_TOOL = SEND_TOOLS["agentmail"]  # the original name, kept for existing callers
MAX_BODY = 20_000
APPROVAL_TTL_SECONDS = 86_400  # an approval of a draft's exact content lives 24 hours (S4-T13)
_EMAIL = re.compile(r"^[^\s@<>,;\"\\]{1,64}@[^\s@<>,;\"\\]{1,190}$")


class ReplyStatus(StrEnum):
    PENDING = "pending"  # waiting for a human
    APPROVED = "approved"  # approved: the send task may run
    REJECTED = "rejected"
    SENT = "sent"
    FAILED = "failed"


class ReplyProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    tenant_id: UUID
    agent_id: UUID
    channel_id: UUID
    event_id: UUID  # the inbound event it answers
    origin_task_id: UUID  # the task whose output it is
    send_task_id: UUID | None  # the separate send task (None while blocked)
    approval_id: UUID | None
    recipient: str
    subject: str
    body: str
    inbox_address: str
    inbox_external_id: str
    payload_digest: str | None  # what the approval is bound to
    blocked_reason: str | None  # why it cannot be sent as things stand (still reviewable)
    status: ReplyStatus
    reviewer_id: UUID | None = None
    decided_at: datetime | None = None
    decision_reason: str | None = None
    error_code: str | None = None
    message_id: str | None = None
    sent_at: datetime | None = None
    created_by: UUID
    created_at: datetime
    updated_at: datetime


class InboundView(BaseModel):
    """The email being answered, as the reviewer needs to see it (untrusted content: shown, never obeyed)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    sender: str
    subject: str
    text: str
    thread_id: str
    message_id: str
    received_at: datetime


class ReplyReview(BaseModel):
    """Everything a human needs to decide on ONE proposal: the exact message, what it answers, the version
    (the content hash), a plain state and whether the thread moved on since the draft was made."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    proposal: ReplyProposal
    inbound: InboundView
    version: str  # the first 12 characters of the content hash the approval is bound to
    state: str  # PENDING_REVIEW, BLOCKED, APPROVED, SENDING, SENT (accepted by the provider), SEND_UNCERTAIN, REJECTED, EXPIRED, SUPERSEDED or FAILED
    thread_changed: bool
    expires_at: datetime | None
    superseded_by: UUID | None = (
        None  # a newer revision replaced this one (it can no longer be decided)
    )
    previous_id: UUID | None = None  # the revision this one replaced
    reconcile_hint: str | None = (
        None  # how a person can check an uncertain send (never an assertion)
    )


class NewReply(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    agent_id: UUID
    channel_id: UUID
    event_id: UUID
    origin_task_id: UUID
    send_task_id: UUID | None
    approval_id: UUID | None
    recipient: str
    subject: str
    body: str
    inbox_address: str
    inbox_external_id: str
    payload_digest: str | None
    blocked_reason: str | None


class ReplyRepository(Protocol):
    def insert(self, principal: TenantPrincipal, new: NewReply) -> tuple[ReplyProposal, bool]:
        """(proposal, created): one proposal per originating task, a repeat returns the stored one."""
        ...

    def get(self, principal: TenantPrincipal, reply_id: UUID) -> ReplyProposal | None: ...

    def find_by_origin(self, principal: TenantPrincipal, task_id: UUID) -> ReplyProposal | None: ...

    def list_replies(
        self, principal: TenantPrincipal, status: ReplyStatus | None, limit: int
    ) -> list[ReplyProposal]: ...

    def decide(
        self, principal: TenantPrincipal, reply_id: UUID, *, status: ReplyStatus, reason: str | None
    ) -> ReplyProposal | None:
        """pending -> approved | rejected by the principal, once (compare-and-set); else None."""
        ...

    def finish(
        self,
        principal: TenantPrincipal,
        reply_id: UUID,
        *,
        status: ReplyStatus,
        error_code: str | None,
        message_id: str | None,
    ) -> ReplyProposal | None:
        """pending | approved -> sent | failed, once (compare-and-set); else None."""
        ...

    def open_sends(self, principal: TenantPrincipal, limit: int) -> list[ReplyProposal]:
        """Proposals with a send task that have no final outcome yet."""
        ...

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
        """failed/outcome_unknown -> sent | failed/confirmed_not_sent, once (compare-and-set). ``note``
        (who resolved it, when, why) is kept in ``decision_reason``, which nothing writes afterwards."""
        ...


class InMemoryReplyRepository:
    def __init__(self, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._clock = clock
        self._lock = Lock()
        self._rows: dict[tuple[UUID, UUID], ReplyProposal] = {}

    def insert(self, principal: TenantPrincipal, new: NewReply) -> tuple[ReplyProposal, bool]:
        tenant, now = principal.tenant.tenant_id, self._clock()
        with self._lock:
            for row in self._rows.values():
                if row.tenant_id == tenant and row.origin_task_id == new.origin_task_id:
                    return row, False
            row = ReplyProposal(
                **new.model_dump(),
                tenant_id=tenant,
                status=ReplyStatus.PENDING,
                created_by=principal.user_id,
                created_at=now,
                updated_at=now,
            )
            self._rows[(tenant, row.id)] = row
            return row, True

    def get(self, principal: TenantPrincipal, reply_id: UUID) -> ReplyProposal | None:
        return self._rows.get((principal.tenant.tenant_id, reply_id))

    def find_by_origin(self, principal: TenantPrincipal, task_id: UUID) -> ReplyProposal | None:
        tenant = principal.tenant.tenant_id
        return next(
            (
                r
                for r in self._rows.values()
                if r.tenant_id == tenant and r.origin_task_id == task_id
            ),
            None,
        )

    def list_replies(
        self, principal: TenantPrincipal, status: ReplyStatus | None, limit: int
    ) -> list[ReplyProposal]:
        tenant = principal.tenant.tenant_id
        rows = [
            r
            for r in self._rows.values()
            if r.tenant_id == tenant and (status is None or r.status is status)
        ]
        return sorted(rows, key=lambda r: (r.created_at, str(r.id)))[:limit]

    def decide(
        self, principal: TenantPrincipal, reply_id: UUID, *, status: ReplyStatus, reason: str | None
    ) -> ReplyProposal | None:
        key, now = (principal.tenant.tenant_id, reply_id), self._clock()
        with self._lock:
            current = self._rows.get(key)
            if current is None or current.status is not ReplyStatus.PENDING:
                return None
            changed = current.model_copy(
                update={
                    "status": status,
                    "reviewer_id": principal.user_id,
                    "decided_at": now,
                    "decision_reason": reason,
                    "updated_at": now,
                }
            )
            self._rows[key] = changed
            return changed

    def finish(
        self,
        principal: TenantPrincipal,
        reply_id: UUID,
        *,
        status: ReplyStatus,
        error_code: str | None,
        message_id: str | None,
    ) -> ReplyProposal | None:
        key, now = (principal.tenant.tenant_id, reply_id), self._clock()
        with self._lock:
            current = self._rows.get(key)
            if current is None or current.status not in (ReplyStatus.PENDING, ReplyStatus.APPROVED):
                return None
            changed = current.model_copy(
                update={
                    "status": status,
                    "error_code": error_code,
                    "message_id": message_id,
                    "sent_at": now if status is ReplyStatus.SENT else None,
                    "updated_at": now,
                }
            )
            self._rows[key] = changed
            return changed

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
        key, now = (principal.tenant.tenant_id, reply_id), self._clock()
        with self._lock:
            current = self._rows.get(key)
            if (
                current is None
                or current.status is not ReplyStatus.FAILED
                or current.error_code != UNCERTAIN
            ):
                return None
            changed = current.model_copy(
                update={
                    "status": status,
                    "error_code": error_code,
                    "message_id": message_id,
                    "decision_reason": note,
                    "sent_at": now if status is ReplyStatus.SENT else None,
                    "updated_at": now,
                }
            )
            self._rows[key] = changed
            return changed

    def open_sends(self, principal: TenantPrincipal, limit: int) -> list[ReplyProposal]:
        tenant = principal.tenant.tenant_id
        rows = [
            r
            for r in self._rows.values()
            if r.tenant_id == tenant
            and r.send_task_id is not None
            and r.status in (ReplyStatus.PENDING, ReplyStatus.APPROVED)
        ]
        return sorted(rows, key=lambda r: (r.created_at, str(r.id)))[:limit]


# A failed send is "uncertain" unless its code proves the provider never accepted the message: a
# timeout, a 5xx, an unreadable success, a lost lease or a worker crash all may have delivered it.
# Nothing ever resends on its own; an uncertain one waits for a person (``resolve``).
UNCERTAIN = "outcome_unknown"
NOT_SENT = "confirmed_not_sent"
DEFINITELY_NOT_SENT = frozenset(
    {
        "approval_rejected", "approval_required", "approval_unavailable", "approval_expired",
        "rate_limited", "credential_unavailable", "invalid_input", "bad_request", "unauthorized",
        "forbidden", "not_found", "not_configured", "unknown_tool", "provider_missing",
        "agent_disabled", "agent_inactive", "connection_not_granted", "connection_unusable",
        "insufficient_scopes", "skill_not_assigned", "task_mismatch", "task_scope_invalid",
        "task_scope_missing", "tool_disabled", "tool_not_required_by_skill",
        "tool_outside_task_scope", "resource_check_failed", "channel_required", "no_channel",
        "send_not_permitted",
    }
)  # fmt: skip


def failure_code(code: str | None) -> str:
    """The code recorded for a failed send task: the task's own when it proves nothing was sent."""
    return code if code in DEFINITELY_NOT_SENT else UNCERTAIN


_THREAD = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_LINE_BREAK = re.compile(r"[\r\n]")
_RFC_ID = re.compile(r"^<[^\s<>]{1,300}>$")


def _threading(provider: str, thread_id: str, message_id: str) -> dict[str, str]:
    """What makes the reply belong to the original conversation, per provider. AgentMail: its reply
    endpoint, addressed by the provider message id. Gmail: threadId plus In-Reply-To/References (the
    RFC Message-ID). A field the original lacks is left out, never invented."""
    if provider in ("agentmail", "agentidentity"):
        return {"reply_to": message_id} if message_id and " " not in message_id else {}
    if provider == "gmail":
        out: dict[str, str] = {}
        if _THREAD.match(thread_id):
            out["thread_id"] = thread_id
        if _RFC_ID.match(message_id):
            out["in_reply_to"] = message_id
        return out
    return {}


def _recipient(sender: str) -> str | None:
    address = parseaddr(sender)[1].strip()
    return address if _EMAIL.match(address) else None


def _subject(original: str) -> str:
    clean = " ".join(original.split())
    clean = clean if re.match(r"(?i)re:\s", clean) else f"Re: {clean or '(no subject)'}"
    return clean[:300]


class ReplyService:
    def __init__(
        self,
        repository: ReplyRepository,
        channels: ChannelRepository,
        agents: AgentRepository,
        tasks: TaskService,
        task_repository: TaskRepository,
        skills: SkillRepository,
        registry: ToolRegistry,
        approval_ttl_seconds: int = APPROVAL_TTL_SECONDS,
        connectors: ConnectorRepository | None = None,
    ) -> None:
        self._connectors = connectors
        self._repo = repository
        self._channels = channels
        self._agents = agents
        self._tasks = tasks
        self._task_repo = task_repository
        self._skills = skills
        self._registry = registry
        self._ttl = approval_ttl_seconds

    # ------------------------------------------------------------------ platform side (service identity)

    def collect(self, service: ServicePrincipal, limit: int = 50) -> list[ReplyProposal]:
        """Make every completed inbound task's proposed reply reviewable. Idempotent."""
        created: list[ReplyProposal] = []
        for task, text in self._tasks.completed_inbound_tasks(service, limit):
            if (task.idempotency_key or "").startswith("email-draft:"):
                continue  # a DRAFT task: its content is the draft, not the model's closing words (below)
            if self._repo.find_by_origin(service.principal, task.id) is not None:
                continue
            proposal = self._propose(service, task.id, task.agent_id, task.input["inbound"], text)
            if proposal is not None:
                created.append(proposal)
        for task, snapshot in self._tasks.completed_draft_tasks(service, limit):
            if self._repo.find_by_origin(service.principal, task.id) is not None:
                continue
            draft_subject, draft_text = snapshot.get("subject"), snapshot.get("text")
            draft_to = snapshot.get("to")
            if not (
                isinstance(draft_subject, str)
                and isinstance(draft_text, str)
                and isinstance(draft_to, list)
            ):
                continue
            proposal = self._propose(
                service, task.id, task.agent_id, task.input["inbound"], draft_text,
                subject=draft_subject, expect_to=[str(x) for x in draft_to],
            )  # fmt: skip
            if proposal is not None:
                created.append(proposal)
        return created

    def _connection_usable(self, sp: TenantPrincipal, connection_id: UUID, agent_id: UUID) -> bool:
        """Active, not past its expiry, and explicitly assigned to THIS agent (the executor checks
        all of it again at send time; this only stops an unsendable proposal being offered)."""
        if self._connectors is None:
            return True
        connection = self._connectors.get_connection(sp, connection_id)
        if connection is None or connection.status is not ConnectionStatus.ACTIVE:
            return False
        if connection.expires_at is not None and connection.expires_at <= datetime.now(UTC):
            return False
        return bool(
            self._connectors.list_grants(sp, connection_id=connection_id, agent_id=agent_id)
        )

    def _send_skill(self, service: ServicePrincipal, agent_id: UUID, send_tool: str) -> UUID | None:
        for assigned in self._skills.list_assignments(service.principal, agent_id):
            if any(ref.name == send_tool for ref in assigned.skill.required_tools):
                return assigned.skill_id
        return None

    def _propose(
        self,
        service: ServicePrincipal,
        origin_task_id: UUID,
        agent_id: UUID | None,
        inbound: dict[str, str],
        text: str,
        *,
        subject: str | None = None,
        expect_to: list[str] | None = None,
    ) -> ReplyProposal | None:
        sp = service.principal
        if agent_id is None:
            return None
        try:
            event = self._channels.get_event(sp, UUID(inbound["event_id"]))
        except (KeyError, ValueError):
            return None
        channel = self._channels.get_channel(sp, event.channel_id) if event else None
        agent = self._agents.get(sp, agent_id)
        recipient = _recipient(event.sender) if event else None
        body = text.strip()[:MAX_BODY]
        if event is None or channel is None or agent is None or recipient is None or not body:
            return None  # nothing a person could review and send
        if expect_to is not None and expect_to != [recipient]:
            return None  # a draft addressed to anyone but the sender is never offered
        subject = subject if subject is not None else _subject(event.subject)
        if not subject or len(subject) > 300 or _LINE_BREAK.search(subject):
            return None
        proposal_id = uuid5(NAMESPACE_URL, f"nexoro-reply:{sp.tenant.tenant_id}:{origin_task_id}")
        assignment = next(
            (
                g
                for g in self._channels.list_assignments(sp, channel_id=channel.id)
                if g.agent_id == agent.id
            ),
            None,
        )
        send_tool = SEND_TOOLS.get(channel.provider, "")
        skill_id = self._send_skill(service, agent.id, send_tool)
        tool = self._registry.tool(send_tool)
        blocked: str | None = None
        if not agent.enabled or agent.lifecycle is not AgentLifecycle.ACTIVE:
            blocked = "agent_unavailable"
        elif channel.status is not ChannelStatus.ACTIVE:
            blocked = "channel_inactive"
        elif assignment is None or not assignment.can_send:
            blocked = "send_not_permitted"
        elif not self._connection_usable(sp, channel.connection_id, agent.id):
            blocked = "connection_unusable"  # revoked, expired, or not assigned to this agent
        elif skill_id is None or tool is None:
            blocked = "agent_lacks_send_skill"
        base = NewReply(
            id=proposal_id,
            agent_id=agent.id,
            channel_id=channel.id,
            event_id=event.id,
            origin_task_id=origin_task_id,
            send_task_id=None,
            approval_id=None,
            recipient=recipient,
            subject=subject,
            body=body,
            inbox_address=channel.address,
            inbox_external_id=channel.external_id,
            payload_digest=None,
            blocked_reason=blocked,
        )
        if blocked is None and skill_id is not None and tool is not None:
            payload = {
                "to": [recipient],
                "subject": subject,
                "text": body,
                **_threading(channel.provider, event.thread_id, event.message_id),
            }
            send = self._tasks.create_for_connector(
                service,
                agent_id=agent.id,
                title=f"Send approved reply to {recipient}"[:200],
                description=f"Reply to {channel.address} thread: {subject}"[:1000],
                input={
                    "reply": {
                        "proposal_id": str(proposal_id),
                        "origin_task_id": str(origin_task_id),
                        "event_id": str(event.id),
                    }
                },
                steps=[
                    StepCreate(
                        title="send",
                        input={
                            "tool_call": {
                                "tool_id": send_tool,
                                "connection_id": str(channel.connection_id),
                                "skill_id": str(skill_id),
                                "input": {**payload, "channel": channel.address},
                            }
                        },
                    )
                ],
                idempotency_key=f"reply:{proposal_id}",
                tool_scope=(send_tool,),
                max_attempts=1,
            )
            resolved = {
                **payload,
                "inbox_id": channel.external_id,
            }  # exactly what the guard will fill
            digest = approval_digest(tool, agent.id, channel.connection_id, send.id, resolved)
            asked = self._task_repo.request_approval(
                sp,
                send.id,
                NewApproval(
                    step_id=None,
                    agent_id=agent.id,
                    tool_id=send_tool,
                    tool_version=tool.version,
                    connection_id=channel.connection_id,
                    payload=resolved,
                    payload_digest=digest,
                    ttl_seconds=self._ttl,
                ),
            )
            if asked is None:
                return None  # the send task finished already: nothing to approve
            base = base.model_copy(
                update={
                    "send_task_id": send.id,
                    "approval_id": asked[0].id,
                    "payload_digest": digest,
                }
            )
        stored, made = self._repo.insert(sp, base)
        if made:
            telemetry.log(
                "reply.proposed",
                tenant_id=sp.tenant.tenant_id,
                reply_id=stored.id,
                agent_id=stored.agent_id,
                blocked=stored.blocked_reason,
            )
        return stored

    def sync(self, service: ServicePrincipal, limit: int = 50) -> int:
        """Record what became of each send task: ``sent`` (with the provider's message id) or
        ``failed`` (a fixed code). Idempotent; returns how many proposals reached a final state."""
        done = 0
        for proposal in self._repo.open_sends(service.principal, limit):
            if proposal.send_task_id is None:
                continue
            outcome = self._tasks.connector_task_outcome(service, proposal.send_task_id)
            if outcome is None:
                continue
            task, result = outcome
            if task.status is TaskStatus.COMPLETED:
                message = result.get("message_id")
                final = self._repo.finish(
                    service.principal,
                    proposal.id,
                    status=ReplyStatus.SENT,
                    error_code=None,
                    message_id=message[:300] if isinstance(message, str) else None,
                )
            elif task.status in (TaskStatus.FAILED, TaskStatus.CANCELLED):
                final = self._repo.finish(
                    service.principal,
                    proposal.id,
                    status=ReplyStatus.FAILED,
                    error_code=failure_code(task.error_code),
                    message_id=None,
                )
            else:
                continue
            if final is not None:
                done += 1
                telemetry.log(
                    "reply.outcome",
                    tenant_id=final.tenant_id,
                    reply_id=final.id,
                    outcome=final.status.value,
                    error_code=final.error_code,
                )
        return done

    # ------------------------------------------------------------------ human side

    def list_uncertain(self, principal: TenantPrincipal, limit: int = 50) -> list[ReplyProposal]:
        """Sends whose outcome nobody can vouch for: the provider may already have delivered them."""
        self._require_read(principal)
        failed = self._repo.list_replies(principal, ReplyStatus.FAILED, 200)
        return [p for p in failed if p.error_code == UNCERTAIN][: min(max(limit, 1), 200)]

    def resolve(
        self,
        principal: TenantPrincipal,
        reply_id: UUID,
        *,
        delivered: bool,
        message_id: str | None = None,
        note: str | None = None,
    ) -> ReplyProposal:
        """A person checked the mailbox's Sent folder and records the truth about an uncertain send:
        the provider accepted it (final: sent) or did not (final: confirmed not sent). Owner only, once;
        who resolved it, when and why is kept in the proposal. Never resends: a new message needs a new
        proposal."""
        self._require_reviewer(principal)
        self.get_proposal(principal, reply_id)  # 404 across tenants
        stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        record = (
            f"resolved by {principal.user_id} at {stamp}: {'sent' if delivered else 'not sent'}"
        )
        if note and note.strip():
            record += f": {' '.join(note.split())}"
        done = self._repo.resolve_uncertain(
            principal,
            reply_id,
            status=ReplyStatus.SENT if delivered else ReplyStatus.FAILED,
            error_code=None if delivered else NOT_SENT,
            message_id=(message_id or "")[:300] or None,
            note=record[:500],
        )
        if done is None:
            raise ConflictError  # not uncertain (or already resolved)
        telemetry.log(
            "reply.resolved",
            tenant_id=done.tenant_id,
            reply_id=done.id,
            delivered=delivered,
            reviewer_id=principal.user_id,
        )
        return done

    @staticmethod
    def _require_read(principal: TenantPrincipal) -> None:
        if principal.tenant.role not in MANAGE_ROLES:
            raise PermissionDeniedError

    @staticmethod
    def require_owner(principal: TenantPrincipal) -> None:
        """Only a human owner decides, edits or resolves (checked before any platform identity is used)."""
        ReplyService._require_reviewer(principal)

    @staticmethod
    def _require_reviewer(principal: TenantPrincipal) -> None:
        if principal.tenant.role is not TenantRole.OWNER:  # the existing approval rule
            raise PermissionDeniedError

    def list_proposals(
        self, principal: TenantPrincipal, status: ReplyStatus | None = None, limit: int = 50
    ) -> list[ReplyProposal]:
        self._require_read(principal)
        return self._repo.list_replies(principal, status, min(max(limit, 1), 200))

    def get_proposal(self, principal: TenantPrincipal, reply_id: UUID) -> ReplyProposal:
        self._require_read(principal)
        found = self._repo.get(principal, reply_id)
        if found is None:
            raise TenantNotFoundError
        return found

    def _thread_changed(self, principal: TenantPrincipal, proposal: ReplyProposal) -> bool:
        """DB-only: a LATER inbound message of the same thread is stored (what was already pulled)."""
        event = self._channels.get_event(principal, proposal.event_id)
        if event is None:
            return False
        return any(
            other.thread_id == event.thread_id
            and other.id != event.id
            and other.received_at > event.received_at
            for other in self._channels.list_events(principal, proposal.channel_id, 200)
        )

    def _successor(
        self, principal: TenantPrincipal, proposal: ReplyProposal
    ) -> ReplyProposal | None:
        """The revision that replaced this proposal: its origin is this proposal's send task (one per task)."""
        if proposal.send_task_id is None:
            return None
        return self._repo.find_by_origin(principal, proposal.send_task_id)

    def _predecessor(self, principal: TenantPrincipal, proposal: ReplyProposal) -> UUID | None:
        return next(
            (
                p.id
                for p in self._repo.list_replies(principal, None, 200)
                if p.send_task_id == proposal.origin_task_id
            ),
            None,
        )

    def _hint(self, principal: TenantPrincipal, proposal: ReplyProposal) -> str:
        """Where a person can look to settle an uncertain send. Nexoro makes no automatic provider query
        and never resends; whatever the Sent folder shows is what the owner records."""
        channel = self._channels.get_channel(principal, proposal.channel_id)
        where = (
            f"Search the Sent folder of {proposal.inbox_address} (Gmail: in:sent to:{proposal.recipient})"
            if channel is not None and channel.provider == "gmail"
            else f"Look in the sent messages of the inbox {proposal.inbox_address} in the provider's console"
        )
        return (
            f"{where} for the subject '{proposal.subject}' to {proposal.recipient}. If it is there, record "
            "it as sent (the provider accepted it; that is not proof of delivery); if it is not, "
            "record it as not sent. Nothing is ever resent automatically."
        )

    def revise(
        self,
        principal: TenantPrincipal,
        service: ServicePrincipal,
        reply_id: UUID,
        *,
        subject: str | None = None,
        body: str | None = None,
    ) -> ReplyProposal:
        """Replace a proposal by a NEW immutable one: an edit (new subject and/or body) or a renewal of
        a lapsed approval (same content). Owner only. The old proposal and its approval stay as they
        were (the approval is revoked or rejected, never revived, and an expired one stays expired); the
        new one has its own send task, content hash and approval, which a person must decide again. The
        chain is linear: the new proposal's origin is the old one's send task, so concurrent revisions
        of one proposal collapse to one (a different edit loses with ``ConflictError``)."""
        self._require_reviewer(principal)
        old = self.get_proposal(principal, reply_id)  # 404 across tenants
        if service.principal.tenant.tenant_id != principal.tenant.tenant_id:
            raise PermissionDeniedError
        if old.send_task_id is None or old.approval_id is None or old.payload_digest is None:
            raise ConflictError  # blocked: nothing was ever offered for approval
        new_subject = subject if subject is not None else old.subject
        new_body = (body if body is not None else old.body).strip()[:MAX_BODY]
        if not new_body or not new_subject or len(new_subject) > 300:
            raise ConflictError
        if _LINE_BREAK.search(new_subject):
            raise ConflictError
        existing = self._successor(principal, old)
        if existing is not None:
            if (existing.subject, existing.body) == (new_subject, new_body):
                return existing  # the same revision asked again
            raise ConflictError  # someone already revised it differently
        lapsed = old.status is ReplyStatus.FAILED and old.error_code == "approval_expired"
        if not (old.status in (ReplyStatus.PENDING, ReplyStatus.APPROVED) or lapsed):
            raise ConflictError  # decided, sent, or of unknown outcome: never revised
        approval = self._tasks.get_approval(principal, old.approval_id)
        unchanged = (new_subject, new_body) == (old.subject, old.body)
        if unchanged and approval.status is not ApprovalStatus.EXPIRED:
            raise ConflictError  # nothing changed and nothing lapsed
        self._withdraw(principal, old, approval.status)
        fresh = self._propose(
            service,
            old.send_task_id,
            old.agent_id,
            {"event_id": str(old.event_id)},
            new_body,
            subject=new_subject,
            expect_to=[old.recipient],
        )
        if fresh is None or (fresh.subject, fresh.body) != (new_subject, new_body):
            raise ConflictError  # could not be proposed, or a concurrent different revision won
        telemetry.log(
            "reply.revised",
            tenant_id=fresh.tenant_id,
            reply_id=fresh.id,
            previous_id=old.id,
            reviewer_id=principal.user_id,
        )
        return fresh

    def _withdraw(
        self, principal: TenantPrincipal, old: ReplyProposal, seen: ApprovalStatus
    ) -> None:
        """Make the old approval unusable before a revision exists. A consumed approval means the send
        ran (or is running): that is never revised."""
        if old.approval_id is None or old.payload_digest is None:
            raise ConflictError
        try:
            if seen is ApprovalStatus.PENDING:
                reason = "superseded by a revision"
                self._tasks.reject(
                    principal,
                    old.approval_id,
                    ApprovalDecision(payload_digest=old.payload_digest, reason=reason),
                )
            elif seen is ApprovalStatus.APPROVED:
                self._tasks.revoke_approval(principal, old.approval_id)
        except ConflictError:
            pass  # lost a race or it just lapsed: judged by the re-read below
        now = self._tasks.get_approval(principal, old.approval_id).status
        if now not in (ApprovalStatus.REJECTED, ApprovalStatus.REVOKED, ApprovalStatus.EXPIRED):
            raise ConflictError  # still usable, or already used

    def review(self, principal: TenantPrincipal, reply_id: UUID) -> ReplyReview:
        """The exact email, the message it answers and a plain state, for the human decision. Read only."""
        proposal = self.get_proposal(principal, reply_id)
        event = self._channels.get_event(principal, proposal.event_id)
        if event is None:
            raise TenantNotFoundError
        approval = (
            self._tasks.get_approval(principal, proposal.approval_id)
            if proposal.approval_id is not None
            else None
        )
        expired = approval is not None and approval.status is ApprovalStatus.EXPIRED
        task = (
            self._tasks.get(principal, proposal.send_task_id)
            if proposal.send_task_id is not None
            else None
        )
        successor = self._successor(principal, proposal)
        if successor is not None:
            state = "SUPERSEDED"
        elif proposal.status is ReplyStatus.PENDING:
            state = (
                "BLOCKED" if proposal.blocked_reason else "EXPIRED" if expired else "PENDING_REVIEW"
            )
        elif proposal.status is ReplyStatus.APPROVED:
            state = (
                "EXPIRED"
                if expired
                else "SENDING"
                if task and task.status is TaskStatus.RUNNING
                else "APPROVED"
            )
        elif proposal.status is ReplyStatus.FAILED:
            state = (
                "SEND_UNCERTAIN"
                if proposal.error_code == UNCERTAIN
                else "EXPIRED"
                if proposal.error_code == "approval_expired"
                else "FAILED"
            )
        else:
            state = proposal.status.value.upper()  # REJECTED or SENT
        return ReplyReview(
            proposal=proposal,
            inbound=InboundView(
                sender=event.sender, subject=event.subject, text=event.text,
                thread_id=event.thread_id, message_id=event.message_id, received_at=event.received_at,
            ),
            version=(proposal.payload_digest or "")[:12],
            state=state,
            thread_changed=self._thread_changed(principal, proposal),
            expires_at=approval.expires_at if approval is not None else None,
            superseded_by=successor.id if successor is not None else None,
            previous_id=self._predecessor(principal, proposal),
            reconcile_hint=self._hint(principal, proposal) if state == "SEND_UNCERTAIN" else None,
        )  # fmt: skip

    def approve(
        self, principal: TenantPrincipal, reply_id: UUID, payload_digest: str
    ) -> ReplyProposal:
        """Approve THIS exact message. ``payload_digest`` is the digest the reviewer was shown; it must
        equal the proposal's (and so the approval gate's). Idempotent for the same reviewer."""
        self._require_reviewer(principal)
        proposal = self.get_proposal(principal, reply_id)
        if self._successor(principal, proposal) is not None:
            raise ConflictError  # a newer revision replaced it: only that one can be decided
        if (
            proposal.approval_id is not None
            and proposal.status in (ReplyStatus.PENDING, ReplyStatus.APPROVED)
            and self._tasks.get_approval(principal, proposal.approval_id).status
            is ApprovalStatus.EXPIRED
        ):
            raise ConflictError  # the 24 hours are over: an old decision authorizes nothing
        if proposal.status is not ReplyStatus.PENDING:
            if (
                proposal.reviewer_id == principal.user_id
                and proposal.status is not ReplyStatus.REJECTED
            ):
                return proposal  # the same person asking again
            raise ConflictError
        if (
            proposal.approval_id is None
            or proposal.payload_digest is None
            or proposal.blocked_reason
        ):
            raise ConflictError  # cannot be sent as things stand
        if payload_digest != proposal.payload_digest:
            raise ConflictError  # a decision about some other message
        if self._thread_changed(principal, proposal):
            raise ConflictError  # a newer message arrived in the thread: a person must look again
        agent = self._agents.get(principal, proposal.agent_id)
        if agent is None or not agent.enabled or agent.lifecycle is not AgentLifecycle.ACTIVE:
            raise ConflictError
        try:
            self._tasks.approve(
                principal,
                proposal.approval_id,
                ApprovalDecision(payload_digest=proposal.payload_digest),
            )
        except (
            ConflictError
        ):  # lost a race, or a crash left the approval decided and the record not
            current = self._tasks.get_approval(principal, proposal.approval_id)
            if not (
                current.status is ApprovalStatus.APPROVED
                and current.decided_by == principal.user_id
            ):
                raise
        done = self._repo.decide(principal, reply_id, status=ReplyStatus.APPROVED, reason=None)
        final = done or self.get_proposal(principal, reply_id)
        if done is not None:
            telemetry.log(
                "reply.approved",
                tenant_id=final.tenant_id,
                reply_id=final.id,
                reviewer_id=principal.user_id,
            )
        return final

    def reject(
        self, principal: TenantPrincipal, reply_id: UUID, reason: str | None = None
    ) -> ReplyProposal:
        self._require_reviewer(principal)
        proposal = self.get_proposal(principal, reply_id)
        if self._successor(principal, proposal) is not None:
            raise ConflictError
        if proposal.status is not ReplyStatus.PENDING:
            if (
                proposal.status is ReplyStatus.REJECTED
                and proposal.reviewer_id == principal.user_id
            ):
                return proposal
            raise ConflictError
        if proposal.approval_id is not None and proposal.payload_digest is not None:
            try:
                self._tasks.reject(
                    principal,
                    proposal.approval_id,
                    ApprovalDecision(payload_digest=proposal.payload_digest, reason=reason),
                )
            except ConflictError:
                current = self._tasks.get_approval(principal, proposal.approval_id)
                if current.status is not ApprovalStatus.REJECTED:
                    raise
        done = self._repo.decide(principal, reply_id, status=ReplyStatus.REJECTED, reason=reason)
        final = done or self.get_proposal(principal, reply_id)
        if done is not None:
            telemetry.log(
                "reply.rejected",
                tenant_id=final.tenant_id,
                reply_id=final.id,
                reviewer_id=principal.user_id,
            )
        return final
