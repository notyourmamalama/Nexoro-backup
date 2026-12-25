# ruff: noqa: E501 - prose docstrings
"""Communication channels for an authorized tenant principal, and the inbound-event pipeline.

Who may do what:
- provisioning, assigning, changing permissions on or deactivating a channel (a billable external
  identity and a grant of access to it): tenant OWNER only;
- listing channels, assignments and events: owner or member (viewers get 403);
- USING a channel: only an agent assigned to it, through the tool executor, which still demands the
  agent's grant on the connection, its skill, the task's tool scope and, for anything outbound, the
  assignment's send permission AND a human approval of the exact payload. ``guard`` below is the
  last gate: it fills the inbox from the CALLING agent's own assignment, so no agent can name or
  reach another inbox. Agents never see provider credentials: the executor opens them.

A channel is the TENANT's. It is DEDICATED (assigned to exactly one agent, at creation) or SHARED
(assigned to several, each with its own permissions). The provider's id is an attribute of it.

Inbound: the delivery is authenticated by its signature before anything is parsed, parsed by the
vendor adapter into one normalised shape, matched to an active channel of THIS tenant and connection,
and stored once per provider event id (duplicate deliveries are acknowledged, not stored again).
Content is untrusted data and stored bounded; nothing here acts on it."""

import hashlib
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable
from uuid import UUID, uuid4

from app.agents.models import Agent, AgentLifecycle
from app.agents.repository import AgentRepository
from app.agents.service import MANAGE_ROLES
from app.comms.models import (
    MAX_SHORT,
    MAX_TEXT,
    Assignment,
    CallEvent,
    Channel,
    ChannelEvent,
    ChannelKind,
    ChannelStatus,
    EventOwner,
    EventStatus,
    InboundMessage,
    NewChannel,
    NewChannelEvent,
    ProvisionedInbox,
    event_owner,
)
from app.comms.repository import ChannelRepository
from app.comms.webhook import WebhookError, verify
from app.connectors.crypto import CredentialError
from app.connectors.executor import ResourceDenied
from app.connectors.models import AuthType, Connection, ConnectionStatus, ToolDefinition, ToolRisk
from app.connectors.provider import ProviderError, ToolRegistry
from app.connectors.repository import ConnectorRepository
from app.connectors.service import ConnectionService
from app.core.security.contracts import (
    PermissionDeniedError,
    TenantNotFoundError,
    TenantPrincipal,
    TenantRole,
)
from app.core.security.service_identity import ServicePrincipal
from app.entitlements import MAILBOXES_OFF, EntitlementError
from app.skills.errors import ConflictError, InvalidReferenceError, UpstreamError

logger = logging.getLogger("nexoro.comms")


@runtime_checkable
class MailProvider(Protocol):
    """What an email vendor adapter offers beyond the tool surface. The core knows only this."""

    def create_inbox(
        self, api_key: str, username: str, display_name: str, client_id: str
    ) -> ProvisionedInbox: ...

    def parse_event(self, payload: Mapping[str, Any]) -> InboundMessage | None: ...


@runtime_checkable
class MailboxProvider(Protocol):
    """An OAuth mailbox the user already owns (Gmail): nothing is provisioned, only adopted."""

    def mailbox_address(self, token: str) -> str: ...


@runtime_checkable
class IdentityProvider(Protocol):
    """A workspace or number the tenant already holds at a messaging provider: it receives events and is
    adopted as a channel, never provisioned. ``parse_event`` returns None for the platform's OWN
    messages, so a reply is never answered. Optional: ``verify_webhook``, ``handshake``."""

    channel_kind: ChannelKind
    send_tool: str

    def parse_event(self, payload: Mapping[str, Any]) -> InboundMessage | None: ...

    def channel_identity(self, token: str) -> tuple[str, str]:
        """(the provider's id of the identity, the address shown to people)."""
        ...


def channel_guards[T](registry: ToolRegistry, guard: T) -> dict[str, T]:
    """Every messaging connector's tools go through the channel guard: no per-provider wiring."""
    return {p.spec.id: guard for p in registry.providers() if isinstance(p, IdentityProvider)}


class WebhookRejected(Exception):  # noqa: N818 - an HTTP-level refusal, carries no detail
    """The delivery failed authentication or was malformed."""


@dataclass(frozen=True, slots=True)
class IngestResult:
    status: str  # stored | duplicate | ignored
    channel_id: UUID | None = None
    event_id: UUID | None = None  # the stored row, for routing
    challenge: str | None = None  # a verified setup handshake to answer


def _usable(agent: Agent | None) -> bool:
    return agent is not None and agent.enabled and agent.lifecycle is AgentLifecycle.ACTIVE


class ChannelService:
    def __init__(
        self,
        repository: ChannelRepository,
        connections: ConnectionService,
        registry: ToolRegistry,
        agents: AgentRepository,
    ) -> None:
        self._repo = repository
        self._connections = connections
        self._registry = registry
        self._agents = agents

    @staticmethod
    def _require_manage(principal: TenantPrincipal) -> None:
        if principal.tenant.role not in MANAGE_ROLES:
            raise PermissionDeniedError

    @staticmethod
    def _require_owner(principal: TenantPrincipal) -> None:
        if principal.tenant.role is not TenantRole.OWNER:
            raise PermissionDeniedError

    def _live_agent(self, principal: TenantPrincipal, agent_id: UUID) -> Agent:
        agent = self._agents.get(principal, agent_id)
        if agent is None:
            raise TenantNotFoundError  # another tenant's agent looks absent
        if not _usable(agent):
            raise ConflictError  # disabled or retired
        return agent

    # ------------------------------------------------------------------ lifecycle

    def provision(
        self,
        principal: TenantPrincipal,
        connection_id: UUID,
        username: str,
        display_name: str,
        *,
        agent_id: UUID | None = None,
        can_send: bool = False,
    ) -> Channel:
        """An email inbox at the provider. With ``agent_id`` it is DEDICATED to that agent; without
        it the channel is SHARED and nobody has access until the owner assigns agents. The client id
        sent to the provider is derived from tenant, connection and username, so a retry after a
        failed local write returns the same inbox instead of creating (and paying for) another."""
        self._require_owner(principal)
        self._repo.require_mailboxes(principal)  # before any provider is asked
        connection = self._connections.get(principal, connection_id)  # 404 across tenants
        if (
            connection.status is not ConnectionStatus.ACTIVE
            or connection.auth_type is not AuthType.API_KEY
        ):
            raise ConflictError
        provider = self._registry.provider(connection.connector_id)
        if provider is None or not isinstance(provider, MailProvider):
            raise ConflictError
        agent: Agent | None = None
        if agent_id is not None:
            agent = self._live_agent(principal, agent_id)
        elif can_send:
            raise ConflictError  # a shared channel grants no one anything yet
        # A provider may declare ONE identity per agent (and its own gate). Then a refused request never
        # reaches the provider, and an identity this agent already has is returned, not asked for again.
        single = bool(getattr(provider, "single_identity_per_agent", False))
        if single:
            gate = getattr(provider, "allows_provisioning", None)
            if agent is None or gate is None or not gate(username, agent.name, can_send):
                raise InvalidReferenceError
            linked = self._linked_identity(principal, connection, agent.id)
            if linked is not None:
                return linked
        raw = f"{principal.tenant.tenant_id}|{connection_id}|{username}"
        try:
            key = self._connections.access_token(principal, connection)
            inbox = provider.create_inbox(
                key, username, display_name, "nx-" + hashlib.sha256(raw.encode()).hexdigest()[:40]
            )
        except (CredentialError, ProviderError) as error:
            code = getattr(error, "code", "credential")
            logger.warning("channel provisioning failed (%s)", code)
            if code == "conflict":  # the provider says the name is taken: permanent, not an outage
                raise ConflictError from None
            raise UpstreamError from None
        try:
            channel = self._repo.insert_channel(
                principal,
                NewChannel(
                    uuid4(),
                    connection_id,
                    ChannelKind.EMAIL,
                    connection.connector_id,
                    inbox.external_id,
                    inbox.address,
                    shared=agent_id is None,
                ),
            )
        except ConflictError:
            if not single or agent_id is None:
                raise
            # a concurrent request linked the SAME provider identity first (the same idempotency key
            # returns the same identity, and the database allows one channel per identity): join it
            return self._join_linked(principal, connection, inbox.external_id, agent_id)
        if agent_id is not None:
            try:
                self._repo.assign(principal, channel.id, agent_id, can_send)
            except ConflictError:
                if not single or agent_id not in self._assigned_agents(principal, channel.id):
                    raise  # an assignment by the concurrent request that won is not a failure
        return channel

    def _assigned_agents(self, principal: TenantPrincipal, channel_id: UUID) -> set[UUID]:
        return {a.agent_id for a in self._repo.list_assignments(principal, channel_id=channel_id)}

    def _linked_identity(
        self, principal: TenantPrincipal, connection: Connection, agent_id: UUID
    ) -> Channel | None:
        """The agent's active DEDICATED channel on THIS connection of this provider, if any. A channel of
        another agent, another connection or another tenant is never a match."""
        for assignment in self._repo.list_assignments(principal, agent_id=agent_id):
            channel = self._repo.get_channel(principal, assignment.channel_id)
            if (
                channel is not None
                and channel.status is ChannelStatus.ACTIVE
                and not channel.shared
                and channel.connection_id == connection.id
                and channel.provider == connection.connector_id
            ):
                return channel
        return None

    def _join_linked(
        self, principal: TenantPrincipal, connection: Connection, external_id: str, agent_id: UUID
    ) -> Channel:
        channel = self._repo.find_by_external(principal, connection.id, external_id)
        if channel is None or channel.status is not ChannelStatus.ACTIVE or channel.shared:
            raise ConflictError
        assigned = self._assigned_agents(principal, channel.id)
        if assigned and agent_id not in assigned:
            raise ConflictError  # that identity belongs to another agent
        if agent_id not in assigned:
            try:
                self._repo.assign(principal, channel.id, agent_id, False)
            except ConflictError:
                if agent_id not in self._assigned_agents(principal, channel.id):
                    raise
        return channel

    def adopt(
        self,
        principal: TenantPrincipal,
        connection_id: UUID,
        *,
        agent_id: UUID | None = None,
        can_send: bool = False,
        send_scope: str,
        read_scope: str,
    ) -> Channel:
        """Make the mailbox behind an OAuth connection a channel. The address comes from the provider
        (never from the caller); the connection must hold the read scope, and ``can_send`` needs the
        send scope too. Dedicated with ``agent_id``, else shared; one channel per mailbox."""
        self._require_owner(principal)
        self._repo.require_mailboxes(principal)  # before any provider is asked
        connection = self._connections.get(principal, connection_id)  # 404 across tenants
        provider = self._registry.provider(connection.connector_id)
        if (
            connection.status is not ConnectionStatus.ACTIVE
            or connection.auth_type is not AuthType.OAUTH2
            or not isinstance(provider, MailboxProvider)
            or read_scope not in connection.scopes
            or (can_send and send_scope not in connection.scopes)
            or (agent_id is None and can_send)
        ):
            raise ConflictError
        if agent_id is not None:
            self._live_agent(principal, agent_id)
        try:
            address = provider.mailbox_address(
                self._connections.access_token(principal, connection)
            )
        except (CredentialError, ProviderError) as error:
            logger.warning("mailbox lookup failed (%s)", getattr(error, "code", "credential"))
            raise UpstreamError from None
        return self._link(
            principal, connection, ChannelKind.EMAIL, address, address, agent_id, can_send
        )

    def adopt_identity(
        self,
        principal: TenantPrincipal,
        connection_id: UUID,
        *,
        agent_id: UUID | None = None,
        can_send: bool = False,
    ) -> Channel:
        """Make the workspace or number behind a messaging connection a channel. Its id and address come
        from the provider, never from the caller. Dedicated with ``agent_id``, else shared."""
        self._require_owner(principal)
        self._repo.require_mailboxes(principal)  # before any provider is asked
        connection = self._connections.get(principal, connection_id)  # 404 across tenants
        provider = self._registry.provider(connection.connector_id)
        if (
            connection.status is not ConnectionStatus.ACTIVE
            or not isinstance(provider, IdentityProvider)
            or (agent_id is None and can_send)
        ):
            raise ConflictError
        if agent_id is not None:
            self._live_agent(principal, agent_id)
        try:
            external_id, address = provider.channel_identity(
                self._connections.access_token(principal, connection)
            )
        except (CredentialError, ProviderError) as error:
            logger.warning("identity lookup failed (%s)", getattr(error, "code", "credential"))
            raise UpstreamError from None
        return self._link(
            principal,
            connection,
            provider.channel_kind,
            external_id,
            address,
            agent_id,
            can_send,
        )

    def _link(
        self,
        principal: TenantPrincipal,
        connection: Connection,
        kind: ChannelKind,
        external_id: str,
        address: str,
        agent_id: UUID | None,
        can_send: bool,
    ) -> Channel:
        """One channel per identity: created once, then joined only while it is shared and active.
        After a disconnect it follows the new connection (see ``_follow``)."""
        channel = self._repo.find_by_external(principal, connection.id, external_id)
        if channel is None:
            channel = self._follow(principal, connection, external_id, agent_id)
        elif channel.status is not ChannelStatus.ACTIVE or (
            agent_id is not None and not channel.shared
        ):
            raise ConflictError  # a deactivated identity, or a dedicated one that has its agent
        if channel is None:
            channel = self._repo.insert_channel(
                principal,
                NewChannel(
                    uuid4(),
                    connection.id,
                    kind,
                    connection.connector_id,
                    external_id,
                    address,
                    shared=agent_id is None,
                ),
            )
        if agent_id is not None:
            self._repo.assign(principal, channel.id, agent_id, can_send)
        return channel

    def _follow(
        self,
        principal: TenantPrincipal,
        connection: Connection,
        external_id: str,
        agent_id: UUID | None,
    ) -> Channel | None:
        """The tenant's channel for this identity, moved here from a DISCONNECTED connection, or None
        when there is none. No agent keeps access: the owner assigns again."""
        old = self._repo.find_by_identity(principal, connection.connector_id, external_id)
        if old is None:
            return None
        previous = self._connections.get(principal, old.connection_id)
        if (
            old.status is not ChannelStatus.ACTIVE
            or previous.status is not ConnectionStatus.REVOKED
            or (agent_id is None and not old.shared)  # a dedicated one needs its agent
        ):
            raise ConflictError
        moved = self._repo.relink_channel(principal, old.id, previous.id, connection.id)
        if moved is None:
            raise ConflictError
        logger.info("channel moved to a new connection")
        return moved

    def deactivate(self, principal: TenantPrincipal, channel_id: UUID) -> Channel:
        self._require_owner(principal)
        channel = self._repo.deactivate_channel(principal, channel_id)
        if channel is None:
            raise TenantNotFoundError
        return channel

    # ------------------------------------------------------------------ who may use a channel

    def assign(
        self, principal: TenantPrincipal, channel_id: UUID, agent_id: UUID, can_send: bool = False
    ) -> Assignment:
        """Give an agent access to a SHARED channel (read; sending only if ``can_send``)."""
        self._require_owner(principal)
        channel = self._repo.get_channel(principal, channel_id)
        if channel is None:
            raise TenantNotFoundError
        if not channel.shared or channel.status is not ChannelStatus.ACTIVE:
            raise ConflictError  # a dedicated channel belongs to its one agent
        self._live_agent(principal, agent_id)
        return self._repo.assign(principal, channel_id, agent_id, can_send)

    def set_send_permission(
        self, principal: TenantPrincipal, channel_id: UUID, agent_id: UUID, can_send: bool
    ) -> Assignment:
        self._require_owner(principal)
        changed = self._repo.set_can_send(principal, channel_id, agent_id, can_send)
        if changed is None:
            raise TenantNotFoundError
        return changed

    def unassign(self, principal: TenantPrincipal, channel_id: UUID, agent_id: UUID) -> None:
        self._require_owner(principal)
        if not self._repo.unassign(principal, channel_id, agent_id):
            raise TenantNotFoundError

    # ------------------------------------------------------------------ read

    def list_channels(self, principal: TenantPrincipal) -> list[Channel]:
        self._require_manage(principal)
        return self._repo.list_channels(principal)

    def assignments(
        self,
        principal: TenantPrincipal,
        *,
        channel_id: UUID | None = None,
        agent_id: UUID | None = None,
    ) -> list[Assignment]:
        self._require_manage(principal)
        return self._repo.list_assignments(principal, channel_id=channel_id, agent_id=agent_id)

    def events(
        self, principal: TenantPrincipal, channel_id: UUID, limit: int = 50
    ) -> list[ChannelEvent]:
        self._require_manage(principal)
        if self._repo.get_channel(principal, channel_id) is None:
            raise TenantNotFoundError
        return self._repo.list_events(principal, channel_id, min(max(limit, 1), 200))

    # ------------------------------------------------------------------ inbound by pull

    def sync_inbound(
        self,
        principal: TenantPrincipal,
        channel_id: UUID,
        limit: int = 50,
    ) -> dict[str, int]:
        """Pull the channel's mailbox from a provider that offers ``list_inbound`` and store each message
        once (the provider's message id is the event id, so pulling twice stores nothing new). Owner or
        member. The stored events then follow the normal inbound path; nothing here acts on content."""
        self._require_manage(principal)
        return self._pull(principal, channel_id, limit, service=None)

    def pull_for_service(
        self, service: ServicePrincipal, channel_id: UUID, limit: int = 50
    ) -> dict[str, int]:
        """S4-T21: the ONE mailbox pull a viewer-only service identity may make: one ACTIVE Agent Identity
        (planner-owned) channel of its OWN tenant, through the same pull as the owner's route (so duplicates,
        credentials and limits are the same). Another tenant's channel looks absent, a router-owned channel is
        refused, and only a verified ``ServicePrincipal`` is accepted: nothing else is widened for a viewer."""
        if not isinstance(service, ServicePrincipal):
            raise TypeError("a verified service identity is required")
        return self._pull(service.principal, channel_id, limit, service=service)

    def _pull(
        self,
        principal: TenantPrincipal,
        channel_id: UUID,
        limit: int,
        *,
        service: ServicePrincipal | None,
    ) -> dict[str, int]:
        channel = self._repo.get_channel(principal, channel_id)
        if channel is None:
            raise TenantNotFoundError  # another tenant's channel looks absent
        if service is not None and event_owner(channel.provider) is not EventOwner.PLANNER:
            raise PermissionDeniedError  # a service identity pulls only the planner's own mailboxes
        connection = (
            self._connections.get_for_service(service, channel.connection_id)
            if service is not None
            else self._connections.get(principal, channel.connection_id)
        )
        provider = self._registry.provider(channel.provider)
        pull = getattr(provider, "list_inbound", None)
        if (
            channel.status is not ChannelStatus.ACTIVE
            or connection.status is not ConnectionStatus.ACTIVE
            or connection.connector_id != channel.provider
            or pull is None
        ):
            raise ConflictError
        try:
            key = self._connections.access_token(principal, connection)
            messages = pull(key, channel.external_id, channel.address, min(max(limit, 1), 50))
        except (CredentialError, ProviderError) as error:
            logger.warning("inbound sync failed (%s)", getattr(error, "code", "credential"))
            raise UpstreamError from None
        stored = duplicate = 0
        for message in messages:
            _, created = self._repo.insert_event(
                principal,
                NewChannelEvent(
                    id=uuid4(),
                    channel_id=channel.id,
                    event_id=message.event_id,
                    message_id=message.message_id,
                    thread_id=message.thread_id,
                    sender=message.sender[:MAX_SHORT],
                    subject=message.subject[:MAX_SHORT],
                    text=message.text[:MAX_TEXT],
                    received_at=message.received_at,
                ),
            )
            stored, duplicate = stored + created, duplicate + (not created)
        return {"stored": stored, "duplicate": duplicate}

    # ------------------------------------------------------------------ inbound visibility

    def inbound_summary(self, principal: TenantPrincipal) -> dict[str, int]:
        """Events per status (received, routed, skipped, failed, dead); absent means none."""
        self._require_manage(principal)
        return self._repo.event_counts(principal)

    def inbound_events(
        self, principal: TenantPrincipal, status: EventStatus, limit: int = 50
    ) -> list[ChannelEvent]:
        self._require_manage(principal)
        return self._repo.list_events_by_status(principal, status, min(max(limit, 1), 200))

    def requeue_event(self, principal: TenantPrincipal, event_id: UUID) -> ChannelEvent:
        """A person decides a DEAD event deserves another set of attempts. Owner only."""
        self._require_owner(principal)
        event = self._repo.mark_event(
            principal,
            event_id,
            status=EventStatus.FAILED,
            task_id=None,
            error_code=None,
            allowed_from=frozenset({EventStatus.DEAD}),
            retry_in_seconds=0,
            reset_attempts=True,
        )
        if event is None:
            raise ConflictError  # missing, another tenant's, or not dead
        return event

    # ------------------------------------------------------------------ the executor's guard

    def guard(
        self,
        principal: TenantPrincipal,
        agent_id: UUID,
        connection: Connection,
        tool: ToolDefinition,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        """Resolve the inbox a call may touch: one of the CALLING agent's own assigned, active
        channels on this connection. A ``channel`` address may pick among several; anything else
        the caller supplied for the inbox is discarded. Sending needs the assignment's send flag."""
        if not _usable(self._agents.get(principal, agent_id)):
            raise ResourceDenied("agent_inactive")
        try:
            self._repo.require_mailboxes(
                principal
            )  # a plan without mailboxes stops existing ones too
        except EntitlementError:
            raise ResourceDenied(MAILBOXES_OFF) from None
        mine: list[tuple[Channel, Assignment]] = []
        for assignment in self._repo.list_assignments(principal, agent_id=agent_id):
            channel = self._repo.get_channel(principal, assignment.channel_id)
            if (
                channel is not None
                and channel.status is ChannelStatus.ACTIVE
                and channel.connection_id == connection.id
            ):
                mine.append((channel, assignment))
        wanted = args.pop("channel", None)
        if wanted is not None:
            mine = [(c, a) for c, a in mine if c.address == wanted]
        if not mine:
            raise ResourceDenied("no_channel")
        if len(mine) > 1:
            raise ResourceDenied("channel_required")
        channel, assignment = mine[0]
        if tool.risk is ToolRisk.SENSITIVE and not assignment.can_send:
            raise ResourceDenied("send_not_permitted")
        return {**args, "inbox_id": channel.external_id}


class InboundService:
    """Verifies and stores one delivery. It acts only as a tenant's ``ServicePrincipal``: it reads
    the connection and its sealed webhook secret, finds the channel and appends the event. It
    cannot create anything else, and it never routes (``InboundRouter`` does, from stored events)."""

    def __init__(
        self,
        repository: ChannelRepository,
        connector_repository: ConnectorRepository,
        connections: ConnectionService,
        registry: ToolRegistry,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._repo = repository
        self._connectors = connector_repository
        self._connections = connections
        self._registry = registry
        self._clock = clock

    def ingest(
        self,
        service: ServicePrincipal,
        connection_id: UUID,
        headers: Mapping[str, str],
        body: bytes,
    ) -> IngestResult:
        """One webhook delivery for one connection of the service identity's tenant. Raises
        ``WebhookRejected`` for anything unauthentic; every refusal is the same answer."""
        principal = service.principal
        connection = self._connectors.get_connection(principal, connection_id)
        if connection is None:
            raise WebhookRejected
        provider = self._registry.provider(connection.connector_id)
        if (
            connection.status is not ConnectionStatus.ACTIVE
            or provider is None
            or not isinstance(provider, MailProvider | IdentityProvider)
        ):
            raise WebhookRejected
        try:
            secret = self._connections.webhook_secret(principal, connection)
            own = getattr(provider, "verify_webhook", None)  # a vendor with its own scheme
            if own is not None:
                own(secret, headers, body, self._clock())
            else:
                verify(secret, headers, body, self._clock())  # authentic and fresh, BEFORE parsing
            payload = json.loads(body)
        except (CredentialError, WebhookError, ValueError):
            raise WebhookRejected from None
        if not isinstance(payload, dict):
            raise WebhookRejected
        try:
            handshake = getattr(provider, "handshake", None)  # asked only AFTER the signature check
            challenge = handshake(payload) if handshake is not None else None
            if challenge is not None:
                return IngestResult("challenge", challenge=challenge[:MAX_SHORT])
            message = provider.parse_event(payload)
        except ProviderError:
            raise WebhookRejected from None
        if message is None:
            return IngestResult("ignored")  # an event type we do not store: acknowledge, no retry
        channel = self._repo.find_by_external(principal, connection_id, message.external_inbox_id)
        if channel is None or channel.status is not ChannelStatus.ACTIVE:
            return IngestResult("ignored")  # not an inbox of this tenant's: store nothing
        event, created = self._repo.insert_event(
            principal,
            NewChannelEvent(
                id=uuid4(),
                channel_id=channel.id,
                event_id=message.event_id,
                message_id=message.message_id,
                thread_id=message.thread_id,
                sender=message.sender[:MAX_SHORT],
                subject=message.subject[:MAX_SHORT],
                text=message.text[:MAX_TEXT],
                received_at=message.received_at,
            ),
        )
        if isinstance(message, CallEvent):
            # also on a duplicate: the merge is idempotent, so a redelivery repairs a lost write
            self._repo.merge_call(principal, channel.id, message)
        return IngestResult("stored" if created else "duplicate", channel.id, event.id)
