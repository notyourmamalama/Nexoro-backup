# ruff: noqa: E501 - prose docstrings
"""Communication-channel routes and the agent identity view under
``/api/v1/client/tenants/{tenant_id}``, and the ONE unauthenticated route of the platform: the
provider's inbound webhook.

The client routes are guarded like every other; the services decide who may do what (owner:
provision, assign, change permissions, deactivate; owner or member: read). No route returns a
credential.

The webhook route has no user, so it is authenticated by the provider's SIGNATURE over the received
bytes, checked against a secret that only exists sealed inside the tenant's own connection. It acts as
a service identity the composition root supplies per tenant (``webhook_identities``); with none
configured it answers 503 and stores nothing (fail closed). Every rejection is the same bare 401, so
the route reveals nothing about which tenants or connections exist."""

import logging
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from app.agents.models import AgentLifecycle
from app.agents.repository import AgentRepository
from app.agents.service import AgentService
from app.api.client.agents import get_agent_repository
from app.api.client.connectors import (
    get_connection_service,
    get_connector_repository,
    get_tool_executor,
    get_tool_registry,
)
from app.api.client.skills import get_skill_repository
from app.api.client.tasks import get_task_repository, get_task_service
from app.api.deps import no_store, parse_tenant_id, require
from app.comms import pubsub
from app.comms.draft_reconcile import DraftReconciler
from app.comms.drafts import DraftLedger
from app.comms.gmail_sync import GmailSync, SyncFailed
from app.comms.inbound import DraftPlanner, InboundRouter
from app.comms.models import Assignment, Channel, ChannelEvent, EventStatus
from app.comms.replies import (
    ReplyProposal,
    ReplyRepository,
    ReplyReview,
    ReplyService,
    ReplyStatus,
)
from app.comms.repository import ChannelRepository
from app.comms.service import ChannelService, InboundService, WebhookRejected
from app.comms.webhook import MAX_BODY_BYTES
from app.connectors import gmail
from app.connectors.executor import ToolExecutor
from app.connectors.models import AgentToolAccess, ConnectionOut, check_metadata
from app.connectors.provider import ToolRegistry
from app.connectors.repository import ConnectorRepository
from app.connectors.service import ConnectionService, connection_out
from app.core.security.contracts import Permission, TenantNotFoundError, TenantPrincipal
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.skills.repository import SkillRepository
from app.tasks.models import TaskStatus
from app.tasks.repository import TaskRepository
from app.tasks.service import TaskService
from app.usage.service import UsageService

logger = logging.getLogger("nexoro.inbound")

router = APIRouter(
    prefix="/api/v1/client/tenants/{tenant_id}",
    tags=["channels"],
    dependencies=[Depends(no_store)],
)
webhook_router = APIRouter(prefix="/api/v1/webhooks/mail", tags=["channel-webhooks"])
gmail_webhook_router = APIRouter(prefix="/api/v1/webhooks/gmail", tags=["channel-webhooks"])
channel_webhook_router = APIRouter(prefix="/api/v1/webhooks/channels", tags=["channel-webhooks"])

Principal = Annotated[TenantPrincipal, Depends(require(Permission.TENANT_READ))]


def get_channel_repository(request: Request) -> ChannelRepository:
    installed: ChannelRepository | None = getattr(request.app.state, "channel_repository", None)
    if installed is None:
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
    return installed


def get_channel_service(
    repository: Annotated[ChannelRepository, Depends(get_channel_repository)],
    connections: Annotated[ConnectionService, Depends(get_connection_service)],
    registry: Annotated[ToolRegistry, Depends(get_tool_registry)],
    agents: Annotated[AgentRepository, Depends(get_agent_repository)],
) -> ChannelService:
    return ChannelService(repository, connections, registry, agents)


def get_draft_planner(
    repository: Annotated[ChannelRepository, Depends(get_channel_repository)],
    agents: Annotated[AgentRepository, Depends(get_agent_repository)],
    tasks: Annotated[TaskService, Depends(get_task_service)],
    executor: Annotated[ToolExecutor, Depends(get_tool_executor)],
    request: Request,
) -> DraftPlanner:
    aliases = getattr(request.app.state, "tier_aliases", None) or {}
    return DraftPlanner(repository, agents, tasks, executor, aliases)


Connections = Annotated[ConnectionService, Depends(get_connection_service)]
Channels = Annotated[ChannelService, Depends(get_channel_service)]
Drafts = Annotated[DraftPlanner, Depends(get_draft_planner)]


class ApiKeyConnect(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connector_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    label: str = Field(min_length=1, max_length=100)
    api_key: SecretStr = Field(min_length=8, max_length=500)  # never echoed, never logged
    # only for a provider whose owner configures the webhook themselves (Slack)
    signing_secret: SecretStr | None = Field(default=None, min_length=16, max_length=200)
    webhook_base_url: str | None = Field(
        default=None, pattern=r"^https://[^/\s]+/?$", max_length=300
    )
    expires_at: datetime | None = None
    metadata: dict[str, str] = Field(default_factory=dict)

    @field_validator("metadata")
    @classmethod
    def _safe(cls, value: dict[str, str]) -> dict[str, str]:
        return check_metadata(value)


class ReconnectKey(BaseModel):
    model_config = ConfigDict(extra="forbid")

    api_key: SecretStr = Field(min_length=8, max_length=500)  # never echoed, never logged
    signing_secret: SecretStr | None = Field(default=None, min_length=16, max_length=200)
    expires_at: datetime | None = None
    webhook_base_url: str | None = Field(
        default=None, pattern=r"^https://[^/\s]+/?$", max_length=300
    )


class ChannelCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connection_id: UUID
    username: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")
    display_name: str = Field(min_length=1, max_length=100)
    agent_id: UUID | None = None  # set: DEDICATED to that agent; absent: SHARED, assign later
    can_send: bool = False


class ChannelAdopt(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connection_id: UUID
    agent_id: UUID | None = None
    can_send: bool = False


class AssignmentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: UUID
    can_send: bool = False


class SendPermission(BaseModel):
    model_config = ConfigDict(extra="forbid")

    can_send: bool


@router.post(
    "/connections/api-key", response_model=ConnectionOut, status_code=status.HTTP_201_CREATED
)
def connect_api_key(
    principal: Principal, service: Connections, body: ApiKeyConnect
) -> ConnectionOut:
    return connection_out(
        service.connect_api_key(
            principal,
            body.connector_id,
            body.label,
            body.api_key.get_secret_value(),
            body.webhook_base_url,
            body.expires_at,
            body.metadata,
            body.signing_secret.get_secret_value() if body.signing_secret else None,
        )
    )


@router.post("/connections/{connection_id}/reconnect", response_model=ConnectionOut)
def reconnect_api_key(
    connection_id: str, principal: Principal, service: Connections, body: ReconnectKey
) -> ConnectionOut:
    return connection_out(
        service.reconnect_api_key(
            principal,
            parse_tenant_id(connection_id),
            body.api_key.get_secret_value(),
            body.expires_at,
            body.webhook_base_url,
            body.signing_secret.get_secret_value() if body.signing_secret else None,
        )
    )


@router.post("/channels", response_model=Channel, status_code=status.HTTP_201_CREATED)
def provision_channel(principal: Principal, service: Channels, body: ChannelCreate) -> Channel:
    return service.provision(
        principal,
        body.connection_id,
        body.username,
        body.display_name,
        agent_id=body.agent_id,
        can_send=body.can_send,
    )


@router.post("/channels/adopt", response_model=Channel, status_code=status.HTTP_201_CREATED)
def adopt_channel(principal: Principal, service: Channels, body: ChannelAdopt) -> Channel:
    """Owner: make the workspace or number behind a messaging connection a channel."""
    return service.adopt_identity(
        principal, body.connection_id, agent_id=body.agent_id, can_send=body.can_send
    )


@router.post("/channels/{channel_id}/sync")
def sync_channel(
    channel_id: str, principal: Principal, service: Channels, drafts: Drafts
) -> dict[str, int]:
    """Check the mailbox now: stores new inbound messages once each (a provider that supports pulling),
    then runs one planner pass: every event of an Agent Identity channel that is new OR blocked earlier
    gets its ONE pending, unassigned draft task when an agent can be named safely (``blocked`` events keep
    a fixed reason and are retried, bounded). Nothing is assigned, run or sent."""
    result = service.sync_inbound(principal, parse_tenant_id(channel_id))
    swept = drafts.sweep(principal)
    for reason, count in (("blocked", swept.blocked), ("dead", swept.dead)):
        if count:
            logger.info("draft planning: %d event(s) %s", count, reason)
    return {
        **result,
        "draft_tasks": swept.routed,
        "draft_blocked": swept.blocked,
        "draft_dead": swept.dead,
    }


class GmailAdopt(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connection_id: UUID  # an active Gmail OAuth connection; the address comes from Google
    agent_id: UUID | None = None  # set: DEDICATED to that agent; absent: SHARED, assign later
    can_send: bool = False


def _gmail_sync(request: Request, repository: ChannelRepository) -> GmailSync:
    registry = get_tool_registry(request)
    provider = registry.provider(gmail.CONNECTOR_ID)
    if not isinstance(provider, gmail.GmailProvider):
        raise HTTPException(status_code=503)
    push = getattr(request.app.state, "gmail_push", None)
    connector_repository = get_connector_repository(request)
    connections = get_connection_service(
        connector_repository, registry, get_agent_repository(request), request
    )
    return GmailSync(
        repository,
        connector_repository,
        connections,
        provider,
        push[0].topic if push else None,
    )


@router.post("/gmail/mailboxes", response_model=Channel, status_code=status.HTTP_201_CREATED)
def adopt_gmail_mailbox(
    request: Request,
    principal: Principal,
    service: Channels,
    repository: Annotated[ChannelRepository, Depends(get_channel_repository)],
    body: GmailAdopt,
) -> Channel:
    """Owner: make the mailbox behind a Gmail connection a channel (and start Gmail push when the
    deployment has it configured; if that step fails, retry ``/gmail/connections/{id}/watch``)."""
    channel = service.adopt(
        principal,
        body.connection_id,
        agent_id=body.agent_id,
        can_send=body.can_send,
        send_scope=gmail.SEND,
        read_scope=gmail.READONLY,
    )
    if getattr(request.app.state, "gmail_push", None) is not None:
        _gmail_sync(request, repository).watch(principal, body.connection_id)
    return channel


@router.post("/gmail/connections/{connection_id}/watch", response_model=ConnectionOut)
def renew_gmail_watch(
    connection_id: str,
    request: Request,
    principal: Principal,
    service: Channels,
    repository: Annotated[ChannelRepository, Depends(get_channel_repository)],
) -> ConnectionOut:
    return connection_out(
        _gmail_sync(request, repository).watch(principal, parse_tenant_id(connection_id))
    )


class GmailResume(BaseModel):
    model_config = ConfigDict(extra="forbid")

    since: datetime | None = None  # default: the last fully imported time


@router.get("/gmail/connections/{connection_id}/sync")
def gmail_sync_state(
    connection_id: str,
    request: Request,
    principal: Principal,
    repository: Annotated[ChannelRepository, Depends(get_channel_repository)],
) -> dict[str, str | None]:
    """Where the Gmail sync is and whether mail may be missing (``gap``)."""
    return _gmail_sync(request, repository).state(principal, parse_tenant_id(connection_id))


@router.post("/gmail/connections/{connection_id}/resume")
def gmail_resume(
    connection_id: str,
    request: Request,
    principal: Principal,
    repository: Annotated[ChannelRepository, Depends(get_channel_repository)],
    body: GmailResume,
) -> dict[str, object]:
    """Owner: re-import mail since a time after an outage or an expired history; repeat is safe."""
    result = _gmail_sync(request, repository).resume(
        principal, parse_tenant_id(connection_id), body.since
    )
    return {"status": result.status, "stored": len(result.event_ids), "gap": result.gap}


@router.get("/channels", response_model=list[Channel])
def list_channels(principal: Principal, service: Channels) -> list[Channel]:
    return service.list_channels(principal)


@router.post("/channels/{channel_id}/deactivate", response_model=Channel)
def deactivate_channel(channel_id: str, principal: Principal, service: Channels) -> Channel:
    return service.deactivate(principal, parse_tenant_id(channel_id))


@router.get("/channels/{channel_id}/assignments", response_model=list[Assignment])
def list_assignments(channel_id: str, principal: Principal, service: Channels) -> list[Assignment]:
    return service.assignments(principal, channel_id=parse_tenant_id(channel_id))


@router.post(
    "/channels/{channel_id}/assignments",
    response_model=Assignment,
    status_code=status.HTTP_201_CREATED,
)
def assign_channel(
    channel_id: str, principal: Principal, service: Channels, body: AssignmentCreate
) -> Assignment:
    return service.assign(principal, parse_tenant_id(channel_id), body.agent_id, body.can_send)


@router.patch("/channels/{channel_id}/assignments/{agent_id}", response_model=Assignment)
def set_send_permission(
    channel_id: str, agent_id: str, principal: Principal, service: Channels, body: SendPermission
) -> Assignment:
    return service.set_send_permission(
        principal, parse_tenant_id(channel_id), parse_tenant_id(agent_id), body.can_send
    )


@router.delete(
    "/channels/{channel_id}/assignments/{agent_id}", status_code=status.HTTP_204_NO_CONTENT
)
def unassign_channel(
    channel_id: str, agent_id: str, principal: Principal, service: Channels
) -> Response:
    service.unassign(principal, parse_tenant_id(channel_id), parse_tenant_id(agent_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/channels/{channel_id}/events", response_model=list[ChannelEvent])
def channel_events(
    channel_id: str,
    principal: Principal,
    service: Channels,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[ChannelEvent]:
    return service.events(principal, parse_tenant_id(channel_id), limit)


# ---------------------------------------------------------------------- reply review


def get_reply_repository(request: Request) -> ReplyRepository:
    installed: ReplyRepository | None = getattr(request.app.state, "reply_repository", None)
    if installed is None:
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
    return installed


def get_reply_service(
    repository: Annotated[ReplyRepository, Depends(get_reply_repository)],
    channels: Annotated[ChannelRepository, Depends(get_channel_repository)],
    agents: Annotated[AgentRepository, Depends(get_agent_repository)],
    tasks: Annotated[TaskService, Depends(get_task_service)],
    task_repository: Annotated[TaskRepository, Depends(get_task_repository)],
    skills: Annotated[SkillRepository, Depends(get_skill_repository)],
    registry: Annotated[ToolRegistry, Depends(get_tool_registry)],
    connectors: Annotated[ConnectorRepository, Depends(get_connector_repository)],
) -> ReplyService:
    return ReplyService(
        repository,
        channels,
        agents,
        tasks,
        task_repository,
        skills,
        registry,
        connectors=connectors,
    )


Replies = Annotated[ReplyService, Depends(get_reply_service)]


# ------------------------------------------------- drafts whose outcome is unknown (owner only)


def get_draft_reconciler(
    request: Request,
    channels: Annotated[ChannelRepository, Depends(get_channel_repository)],
    connections: Connections,
    connectors: Annotated[ConnectorRepository, Depends(get_connector_repository)],
    registry: Annotated[ToolRegistry, Depends(get_tool_registry)],
    tasks: Annotated[TaskService, Depends(get_task_service)],
) -> DraftReconciler:
    ledger: DraftLedger | None = getattr(request.app.state, "draft_ledger", None)
    if ledger is None:
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
    return DraftReconciler(channels, ledger, connections, connectors, registry, tasks)


Reconciler = Annotated[DraftReconciler, Depends(get_draft_reconciler)]


class UnresolvedDraft(BaseModel):
    event_id: UUID
    task_id: UUID
    agent_id: UUID
    channel_id: UUID
    connection_id: UUID
    mailbox: str
    sender: str
    subject: str
    thread_id: str
    state: str
    error_code: str | None
    created_at: datetime
    updated_at: datetime


class DraftOutcome(BaseModel):
    outcome: str  # recorded, candidate, already_recorded, ambiguous, not_found, refused
    provider_draft_id: str | None = None
    reason: str | None = None


class DraftConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_draft_id: str = Field(min_length=1, max_length=300)  # the candidate the lookup showed


@router.get("/drafts-unresolved", response_model=list[UnresolvedDraft])
def list_unresolved_drafts(
    principal: Principal,
    reconciler: Reconciler,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[UnresolvedDraft]:
    return [
        UnresolvedDraft(
            event_id=d.record.event_id,
            task_id=d.record.task_id,
            agent_id=d.record.agent_id,
            channel_id=d.record.channel_id,
            connection_id=d.channel.connection_id,
            mailbox=d.channel.address,
            sender=d.event.sender,
            subject=d.event.subject,
            thread_id=d.event.thread_id,
            state=d.record.state.value,
            error_code=d.record.error_code,
            created_at=d.record.created_at,
            updated_at=d.record.updated_at,
        )
        for d in reconciler.unresolved(principal, limit)
    ]


@router.post("/drafts/{event_id}/lookup", response_model=DraftOutcome)
def lookup_draft(event_id: str, principal: Principal, reconciler: Reconciler) -> DraftOutcome:
    """ONE read-only provider request. Records nothing."""
    found = reconciler.resolve(principal, parse_tenant_id(event_id))
    return DraftOutcome(
        outcome=found.outcome, provider_draft_id=found.provider_draft_id, reason=found.reason
    )


@router.post("/drafts/{event_id}/confirm", response_model=DraftOutcome)
def confirm_draft(
    event_id: str, principal: Principal, reconciler: Reconciler, body: DraftConfirmation
) -> DraftOutcome:
    """Looks again, and records the draft only if the lookup still proves exactly this id."""
    done = reconciler.resolve(principal, parse_tenant_id(event_id), confirm=body.provider_draft_id)
    return DraftOutcome(
        outcome=done.outcome, provider_draft_id=done.provider_draft_id, reason=done.reason
    )


class ReplyApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")

    payload_digest: str = Field(
        pattern=r"^[0-9a-f]{64}$"
    )  # the digest of the message that was shown


class ReplyRejection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=500)


@router.get("/replies", response_model=list[ReplyProposal])
def list_replies(
    principal: Principal,
    service: Replies,
    status_filter: Annotated[ReplyStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[ReplyProposal]:
    return service.list_proposals(principal, status_filter, limit)


@router.get("/replies/{reply_id}/review", response_model=ReplyReview)
def review_reply(reply_id: str, principal: Principal, service: Replies) -> ReplyReview:
    """What a person needs to decide: the exact message, the email it answers, the version and the state."""
    return service.review(principal, parse_tenant_id(reply_id))


@router.get("/replies/{reply_id}", response_model=ReplyProposal)
def read_reply(reply_id: str, principal: Principal, service: Replies) -> ReplyProposal:
    return service.get_proposal(principal, parse_tenant_id(reply_id))


class ReplyResolution(BaseModel):
    model_config = ConfigDict(extra="forbid")

    delivered: (
        bool  # the owner checked the mailbox: the provider did (or did not) accept the message
    )
    message_id: str | None = Field(default=None, max_length=300)
    note: str | None = Field(default=None, max_length=300)


class ReplyRevision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: str | None = Field(default=None, min_length=1, max_length=300)
    body: str | None = Field(default=None, min_length=1, max_length=20_000)


@router.get("/replies-uncertain", response_model=list[ReplyProposal])
def list_uncertain_replies(
    principal: Principal,
    service: Replies,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[ReplyProposal]:
    """Sends whose outcome is unknown (the provider may have delivered them): never retried."""
    return service.list_uncertain(principal, limit)


@router.post("/replies/{reply_id}/resolve", response_model=ReplyProposal)
def resolve_reply(
    reply_id: str, principal: Principal, service: Replies, body: ReplyResolution
) -> ReplyProposal:
    return service.resolve(
        principal,
        parse_tenant_id(reply_id),
        delivered=body.delivered,
        message_id=body.message_id,
        note=body.note,
    )


@router.post("/replies/{reply_id}/revise", response_model=ReplyProposal)
def revise_reply(
    reply_id: str, principal: Principal, service: Replies, request: Request, body: ReplyRevision
) -> ReplyProposal:
    """Edit or renew a proposal: a NEW proposal with its own hash and approval (the old one is withdrawn)."""
    service.require_owner(principal)
    identities = getattr(request.app.state, "webhook_identities", None)
    identity = identities(principal.tenant.tenant_id) if identities is not None else None
    if identity is None:
        raise HTTPException(status_code=503)  # no platform identity to create the send task with
    return service.revise(
        principal, identity, parse_tenant_id(reply_id), subject=body.subject, body=body.body
    )


@router.post("/replies/{reply_id}/approve", response_model=ReplyProposal)
def approve_reply(
    reply_id: str, principal: Principal, service: Replies, body: ReplyApproval
) -> ReplyProposal:
    return service.approve(principal, parse_tenant_id(reply_id), body.payload_digest)


@router.post("/replies/{reply_id}/reject", response_model=ReplyProposal)
def reject_reply(
    reply_id: str, principal: Principal, service: Replies, body: ReplyRejection
) -> ReplyProposal:
    return service.reject(principal, parse_tenant_id(reply_id), body.reason)


# ---------------------------------------------------------------------- inbound visibility


@router.get("/inbound/summary", response_model=dict[str, int])
def inbound_summary(principal: Principal, service: Channels) -> dict[str, int]:
    return service.inbound_summary(principal)


@router.get("/inbound/events", response_model=list[ChannelEvent])
def inbound_events(
    principal: Principal,
    service: Channels,
    status_filter: Annotated[EventStatus, Query(alias="status")] = EventStatus.FAILED,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[ChannelEvent]:
    return service.inbound_events(principal, status_filter, limit)


@router.post("/inbound/events/{event_id}/requeue", response_model=ChannelEvent)
def requeue_event(event_id: str, principal: Principal, service: Channels) -> ChannelEvent:
    return service.requeue_event(principal, parse_tenant_id(event_id))


# ---------------------------------------------------------------------- agent identity view


class ChannelAccess(BaseModel):
    channel_id: UUID
    kind: str
    address: str
    shared: bool
    status: str
    can_send: bool


class TaskSummary(BaseModel):
    id: UUID
    title: str
    status: TaskStatus
    created_at: datetime


class ExecutionSummary(BaseModel):
    id: UUID
    tool_id: str
    status: str
    error_code: str | None
    task_id: UUID | None
    created_at: datetime


class AgentIdentity(BaseModel):
    """One agent as the platform sees it: who it is, where it sits, what it may use, what it did.
    Assembled from the platform's own records; no provider is a source for any of it."""

    id: UUID
    name: str
    role: str
    kind: str  # lead | specialist
    lifecycle: AgentLifecycle
    enabled: bool
    parent_agent_id: UUID | None
    children: list[UUID]
    created_at: datetime
    channels: list[ChannelAccess]
    connection_ids: list[UUID]
    tools: list[AgentToolAccess]
    recent_tasks: list[TaskSummary]
    recent_executions: list[ExecutionSummary]


@router.get("/agents/{agent_id}/identity", response_model=AgentIdentity)
def agent_identity(
    agent_id: str,
    principal: Principal,
    agents: Annotated[AgentRepository, Depends(get_agent_repository)],
    channels: Channels,
    connections: Connections,
    executor: Annotated[ToolExecutor, Depends(get_tool_executor)],
    tasks: Annotated[TaskService, Depends(get_task_service)],
) -> AgentIdentity:
    service = AgentService(agents)
    agent = service.get(principal, parse_tenant_id(agent_id))  # 404 across tenants
    by_id = {c.id: c for c in channels.list_channels(principal)}
    access = [
        ChannelAccess(
            channel_id=c.id,
            kind=c.kind.value,
            address=c.address,
            shared=c.shared,
            status=c.status.value,
            can_send=g.can_send,
        )
        for g in channels.assignments(principal, agent_id=agent.id)
        if (c := by_id.get(g.channel_id)) is not None
    ]
    grants = [
        g
        for c in connections.list_connections(principal)
        for g in connections.grants(principal, c.id)
        if g.agent_id == agent.id
    ]
    return AgentIdentity(
        id=agent.id,
        name=agent.name,
        role=agent.role,
        kind="lead" if agent.coordinator else "specialist",
        lifecycle=agent.lifecycle,
        enabled=agent.enabled,
        parent_agent_id=agent.parent_agent_id,
        children=[a.id for a in service.list(principal) if a.parent_agent_id == agent.id],
        created_at=agent.created_at,
        channels=access,
        connection_ids=[g.connection_id for g in grants],
        tools=executor.agent_tools(principal, agent.id),
        recent_tasks=[
            TaskSummary(id=t.id, title=t.title, status=t.status, created_at=t.created_at)
            for t in tasks.list_tasks(principal, agent_id=agent.id, limit=10)
        ],
        recent_executions=[
            ExecutionSummary(
                id=e.id,
                tool_id=e.tool_id,
                status=e.status.value,
                error_code=e.error_code,
                task_id=e.task_id,
                created_at=e.created_at,
            )
            for e in connections.executions(principal, agent_id=agent.id, limit=10)
        ],
    )


# ---------------------------------------------------------------------- inbound webhook (public)


@webhook_router.post("/{tenant_id}/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
@channel_webhook_router.post("/{tenant_id}/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
async def inbound(
    tenant_id: str,
    connection_id: str,
    request: Request,
    tasks: Annotated[TaskService, Depends(get_task_service)],
) -> Response:
    identities = getattr(request.app.state, "webhook_identities", None)
    repository: ChannelRepository | None = getattr(request.app.state, "channel_repository", None)
    if identities is None or repository is None:
        raise HTTPException(status_code=503)  # nothing is configured to act for a delivery
    unauthenticated = HTTPException(status_code=401)
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise unauthenticated
    body = await request.body()
    try:
        tenant, connection = parse_tenant_id(tenant_id), parse_tenant_id(connection_id)
    except (HTTPException, TenantNotFoundError):
        raise unauthenticated from None
    service = identities(tenant)  # a verified, single-tenant, viewer-level service identity
    if service is None or service.tenant_id != tenant:
        raise unauthenticated
    registry = get_tool_registry(request)
    connector_repository = get_connector_repository(request)
    agents = get_agent_repository(request)
    connections = get_connection_service(connector_repository, registry, agents, request)
    try:
        result = InboundService(repository, connector_repository, connections, registry).ingest(
            service, connection, dict(request.headers), body
        )
    except WebhookRejected:
        raise unauthenticated from None
    if result.challenge is not None:
        return PlainTextResponse(result.challenge, headers={"X-Content-Type-Options": "nosniff"})
    if result.event_id is not None:  # stored (or a duplicate): route it; failures stay retryable
        try:
            usage_repository = getattr(request.app.state, "usage_repository", None)
            InboundRouter(
                repository,
                agents,
                tasks,
                getattr(request.app.state, "tier_aliases", None) or {},
                usage=UsageService(usage_repository) if usage_repository else None,
                connectors=connector_repository,
            ).process(service, result.event_id)
        except Exception:  # the event is persisted: the sweep retries; the provider needs no retry
            logger.warning("inbound routing failed after storing an event (details withheld)")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@gmail_webhook_router.post("/{tenant_id}/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
async def gmail_push(
    tenant_id: str,
    connection_id: str,
    request: Request,
    tasks: Annotated[TaskService, Depends(get_task_service)],
) -> Response:
    """Google Cloud Pub/Sub push for one Gmail connection. Authenticated by Google's OIDC token
    (audience and service account from configuration) BEFORE the body is read. 204 acknowledges
    (also unusable or irrelevant notifications, which a retry cannot fix); 503 asks Pub/Sub to retry."""
    push = getattr(request.app.state, "gmail_push", None)
    identities = getattr(request.app.state, "webhook_identities", None)
    repository: ChannelRepository | None = getattr(request.app.state, "channel_repository", None)
    if push is None or identities is None or repository is None:
        raise HTTPException(status_code=503)
    unauthenticated = HTTPException(status_code=401)
    config, keys = push
    try:
        pubsub.verify_push(request.headers.get("authorization"), config, keys)
    except pubsub.PushRejected:
        raise unauthenticated from None
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > pubsub.MAX_BODY_BYTES:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    body = await request.body()
    try:
        tenant, connection = parse_tenant_id(tenant_id), parse_tenant_id(connection_id)
    except (HTTPException, TenantNotFoundError):
        raise unauthenticated from None
    service = identities(tenant)
    if service is None or service.tenant_id != tenant:
        raise unauthenticated
    try:
        address, history = pubsub.parse_notification(body)
    except pubsub.PushMalformed:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    registry = get_tool_registry(request)
    provider = registry.provider(gmail.CONNECTOR_ID)
    if not isinstance(provider, gmail.GmailProvider):
        raise HTTPException(status_code=503)
    connector_repository = get_connector_repository(request)
    agents = get_agent_repository(request)
    connections = get_connection_service(connector_repository, registry, agents, request)
    sync = GmailSync(repository, connector_repository, connections, provider, config.topic)
    try:
        result = sync.handle(service, connection, address, history)
    except SyncFailed:
        raise HTTPException(status_code=503) from None
    for event_id in result.event_ids:  # stored: route them; failures stay retryable by the sweep
        try:
            InboundRouter(
                repository, agents, tasks, getattr(request.app.state, "tier_aliases", None) or {}
            ).process(service, event_id)
        except Exception:
            logger.warning("inbound routing failed after storing an event (details withheld)")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
