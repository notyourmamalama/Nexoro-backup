# ruff: noqa: E501 - prose docstrings
"""The owner's phone number operations (S4-T19a): buy, confirm, move, link and release.

OWNER only. They use the organisation key of the existing ``agentidentity`` connection, which is opened
here and handed to the provider call and nothing else; none of this is a tool, so no agent can reach it.
A purchase or release whose outcome is unknown is never repeated, and nothing is released automatically.
Releasing needs its own approval of the exact number through the EXISTING approval engine."""

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

from app.agents.models import Agent, AgentLifecycle
from app.agents.repository import AgentRepository
from app.comms.models import CallSession, Channel, NumberState, PhoneNumber
from app.comms.repository import ChannelRepository
from app.comms.service import ChannelService
from app.comms.webhook import delivery_url
from app.connectors import agentidentity, agentidentity_phone
from app.connectors.crypto import CredentialError
from app.connectors.executor import DEFAULT_APPROVAL_TTL_SECONDS, approval_digest
from app.connectors.models import (
    Connection,
    ConnectionEventType,
    ConnectionStatus,
    ToolDefinition,
    ToolRisk,
)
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
from app.skills.errors import ConflictError, UpstreamError
from app.tasks.models import Approval
from app.tasks.repository import NewApproval, TaskRepository
from app.tasks.service import TaskService

logger = logging.getLogger("nexoro.phone")

# NOT registered anywhere: it only names what a release approval is bound to
RELEASE = ToolDefinition(
    id="phone.release_number", name="Release a phone number", description="Irreversible.",
    connector_id=agentidentity.CONNECTOR_ID, input_schema={"type": "object"}, output_schema={"type": "object"}, required_scopes=(),
    risk=ToolRisk.SENSITIVE,
)  # fmt: skip


class PhoneService:
    def __init__(
        self,
        repository: ChannelRepository,
        connector_repository: ConnectorRepository,
        connections: ConnectionService,
        registry: ToolRegistry,
        agents: AgentRepository,
        channels: ChannelService,
        tasks: TaskService | None = None,
        task_repository: TaskRepository | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._repo = repository
        self._connectors = connector_repository
        self._connections = connections
        self._registry = registry
        self._agents = agents
        self._channels = channels
        self._tasks = tasks
        self._task_repo = task_repository
        self._clock = clock

    # ------------------------------------------------------------------ checks

    @staticmethod
    def _owner(principal: TenantPrincipal) -> None:
        if principal.tenant.role is not TenantRole.OWNER:
            raise PermissionDeniedError

    def _provider(self) -> agentidentity_phone.AgentIdentityPhoneProvider:
        provider = self._registry.provider(agentidentity_phone.CONNECTOR_ID)
        if not isinstance(provider, agentidentity_phone.AgentIdentityPhoneProvider):
            raise ConflictError
        return provider

    def _agent(self, principal: TenantPrincipal, agent_id: UUID) -> Agent:
        agent = self._agents.get(principal, agent_id)
        if agent is None:
            raise TenantNotFoundError
        if not agent.enabled or agent.lifecycle is not AgentLifecycle.ACTIVE:
            raise ConflictError
        return agent

    def _org(self, principal: TenantPrincipal, connection_id: UUID) -> tuple[Connection, str]:
        """The ORGANISATION connection and its key. An agent-key (phone) connection is refused
        before any credential is opened or any request is made."""
        connection = self._connectors.get_connection(principal, connection_id)
        if connection is None:
            raise TenantNotFoundError
        if (
            connection.connector_id != agentidentity.CONNECTOR_ID
            or connection.status is not ConnectionStatus.ACTIVE
        ):
            raise ConflictError
        try:
            return connection, self._connections.access_token(principal, connection)
        except (CredentialError, ProviderError):
            raise UpstreamError from None

    def number(self, principal: TenantPrincipal, number_id: UUID) -> PhoneNumber:
        self._owner(principal)
        found = self._repo.get_number(principal, number_id)
        if found is None:
            raise TenantNotFoundError
        return found

    def _audit(
        self,
        principal: TenantPrincipal,
        number: PhoneNumber,
        kind: ConnectionEventType,
        **detail: str,
    ) -> None:
        self._connectors.log_event(
            principal, number.org_connection_id, kind, number.agent_id,
            phone_number_id=str(number.id), **detail,
        )  # fmt: skip

    def _save(
        self, principal: TenantPrincipal, record: PhoneNumber, **changes: object
    ) -> PhoneNumber:
        return self._repo.update_number(principal, record.model_copy(update=changes))

    def _confirm(
        self, principal: TenantPrincipal, number: PhoneNumber, org_key: str
    ) -> PhoneNumber:
        """``active`` only when the provider reads back as declining; anything else is ``unsafe``."""
        try:
            self._provider().make_decline_with_voicemail(org_key, number.identity_id)
        except ProviderError as error:
            logger.warning("incoming action not confirmed (%s)", error.code)
            self._audit(
                principal, number, ConnectionEventType.INCOMING_ACTION_SET, result="unconfirmed"
            )
            return self._save(principal, number, state=NumberState.UNSAFE, verified_at=None)
        self._audit(principal, number, ConnectionEventType.INCOMING_ACTION_SET, result="confirmed")
        return self._save(principal, number, state=NumberState.ACTIVE, verified_at=self._clock())

    # ------------------------------------------------------------------ operations

    def provision(
        self,
        principal: TenantPrincipal,
        org_connection_id: UUID,
        agent_id: UUID,
        identity_id: str,
        state: str | None = None,
    ) -> PhoneNumber:
        self._owner(principal)
        self._agent(principal, agent_id)
        connection, org_key = self._org(principal, org_connection_id)
        provider = self._provider()
        number = self._repo.insert_number(
            principal, agent_id, connection.id, identity_id
        )  # one per agent
        try:
            ref, e164 = provider.provision_number(org_key, identity_id, state, str(number.id))
        except ProviderError as error:
            sure = provider.failure_is_definite(error)
            logger.warning("number purchase failed (%s, definite=%s)", error.code, sure)
            self._save(
                principal, number, state=NumberState.FAILED if sure else NumberState.UNCERTAIN
            )
            raise UpstreamError from None
        number = self._save(
            principal, number, provider_number_id=ref, number=e164, state=NumberState.UNSAFE
        )
        self._audit(principal, number, ConnectionEventType.NUMBER_PROVISIONED)
        return self._confirm(principal, number, org_key)

    def verify(self, principal: TenantPrincipal, number_id: UUID) -> PhoneNumber:
        """Set the declining behaviour again and read it back."""
        number = self.number(principal, number_id)
        if number.state not in (NumberState.ACTIVE, NumberState.UNSAFE):
            raise ConflictError
        return self._confirm(principal, number, self._org(principal, number.org_connection_id)[1])

    def _deactivate_channels(self, principal: TenantPrincipal, number: PhoneNumber) -> None:
        for channel in self._repo.list_channels(principal):
            if (
                channel.provider == agentidentity_phone.CONNECTOR_ID
                and channel.external_id == number.number
            ):
                self._repo.deactivate_channel(principal, channel.id)

    def move(
        self, principal: TenantPrincipal, number_id: UUID, agent_id: UUID, identity_id: str
    ) -> PhoneNumber:
        """Give the number to another agent. Its old channel stops at once; the new agent needs its
        own key connection (``link``)."""
        number = self.number(principal, number_id)
        if (
            number.state not in (NumberState.ACTIVE, NumberState.UNSAFE)
            or number.provider_number_id is None
        ):
            raise ConflictError
        self._agent(principal, agent_id)
        _, org_key = self._org(principal, number.org_connection_id)
        moved = self._save(
            principal, number, agent_id=agent_id, state=NumberState.UNCERTAIN
        )  # one per agent
        provider = self._provider()
        try:
            provider.move_number(org_key, number.provider_number_id, identity_id)
        except ProviderError as error:
            if provider.failure_is_definite(error):
                self._save(principal, moved, agent_id=number.agent_id, state=number.state)
            raise UpstreamError from None
        self._deactivate_channels(principal, number)
        moved = self._save(principal, moved, identity_id=identity_id, state=NumberState.UNSAFE)
        self._audit(principal, moved, ConnectionEventType.NUMBER_MOVED)
        return self._confirm(principal, moved, org_key)

    def _subscribe(
        self, principal: TenantPrincipal, number: PhoneNumber, connection: Connection, base_url: str
    ) -> None:
        """Once per connection: subscribe with the organisation key, seal the secret on the phone
        connection. A failure is not retried; the key itself is never stored there."""
        try:
            self._connections.webhook_secret(principal, connection)
            return  # already subscribed
        except CredentialError:
            pass
        _, org_key = self._org(principal, number.org_connection_id)
        provider = self._provider()
        url = delivery_url(base_url, principal.tenant.tenant_id, connection.id, provider)
        try:
            secret = provider.subscribe(org_key, number.identity_id, url)
        except ProviderError as error:
            logger.warning("webhook subscription failed (%s)", error.code)
            raise UpstreamError from None
        self._connections.set_webhook_secret(principal, connection, secret)

    def link(
        self,
        principal: TenantPrincipal,
        number_id: UUID,
        connection_id: UUID,
        webhook_base_url: str,
    ) -> Channel:
        """Make the number a channel through the agent's own key connection, and assign the number's
        agent and the Lead. The key must see exactly this number. Calls can only be sent to a
        number confirmed to decline."""
        number = self.number(principal, number_id)
        if number.state is not NumberState.ACTIVE:
            raise ConflictError
        connection = self._connectors.get_connection(principal, connection_id)
        if connection is None:
            raise TenantNotFoundError
        if connection.connector_id != agentidentity_phone.CONNECTOR_ID:
            raise ConflictError
        try:
            seen, _ = self._provider().channel_identity(
                self._connections.access_token(principal, connection)
            )
        except (CredentialError, ProviderError):
            raise UpstreamError from None
        if seen != number.number:
            raise ConflictError  # that key belongs to another agent's number
        self._subscribe(principal, number, connection, webhook_base_url)
        channel = self._channels.adopt_identity(principal, connection.id)
        leads = [
            a.id
            for a in self._agents.list(principal)
            if a.coordinator and a.enabled and a.lifecycle is AgentLifecycle.ACTIVE
        ]
        assigned = {
            a.agent_id for a in self._repo.list_assignments(principal, channel_id=channel.id)
        }
        for agent_id in dict.fromkeys([number.agent_id, *leads[:1]]):
            if agent_id not in assigned:
                self._repo.assign(principal, channel.id, agent_id, False)
        return channel

    # ------------------------------------------------------------------ release (irreversible)

    def _release_digest(self, number: PhoneNumber, task_id: UUID) -> tuple[str, dict[str, str]]:
        payload = {
            "number": number.number or "",
            "provider_number_id": number.provider_number_id or "",
        }
        return approval_digest(
            RELEASE, number.agent_id, number.org_connection_id, task_id, payload
        ), payload

    def request_release(
        self, principal: TenantPrincipal, service: ServicePrincipal, number_id: UUID
    ) -> Approval:
        """Ask for approval to release THIS number. The tenant's service identity is the requester,
        so the owner can decide it; nothing is sent to the provider."""
        number = self.number(principal, number_id)
        if (
            self._tasks is None
            or self._task_repo is None
            or service.principal.tenant.tenant_id != number.tenant_id
        ):
            raise ConflictError
        if number.provider_number_id is None or number.state is NumberState.RELEASED:
            raise ConflictError
        holder = self._tasks.create_approval_holder(
            service,
            title=f"Release phone number {number.number}",
            input={"phone_number_id": str(number.id)},
            idempotency_key=f"phone-release:{uuid4()}",
        )
        digest, payload = self._release_digest(number, holder.id)
        asked = self._task_repo.request_approval(
            service.principal,
            holder.id,
            NewApproval(
                step_id=None, agent_id=number.agent_id, tool_id=RELEASE.id, tool_version=RELEASE.version,
                connection_id=number.org_connection_id, payload=payload, payload_digest=digest,
                ttl_seconds=DEFAULT_APPROVAL_TTL_SECONDS,
            ),
        )  # fmt: skip
        if asked is None:
            raise ConflictError
        self._audit(
            principal, number, ConnectionEventType.RELEASE_REQUESTED, approval_id=str(asked[0].id)
        )
        return asked[0]

    def release(
        self, principal: TenantPrincipal, number_id: UUID, approval_id: UUID
    ) -> PhoneNumber:
        """Consume the approval of exactly this number (once), then release it."""
        number = self.number(principal, number_id)
        if (
            self._task_repo is None
            or number.provider_number_id is None
            or number.state is NumberState.RELEASED
        ):
            raise ConflictError
        _, org_key = self._org(principal, number.org_connection_id)
        approval = self._task_repo.get_approval(principal, approval_id)
        if approval is None:
            raise TenantNotFoundError
        digest, _ = self._release_digest(number, approval.task_id)
        if (
            approval.tool_id != RELEASE.id
            or approval.payload_digest != digest
            or self._task_repo.consume_approval(principal, approval.task_id, digest) is None
        ):
            raise ConflictError  # not approved, another number, or already used
        provider = self._provider()
        try:
            provider.release_number(org_key, number.provider_number_id)
        except ProviderError as error:
            if not provider.failure_is_definite(error):
                self._save(principal, number, state=NumberState.UNCERTAIN)
            raise UpstreamError from None
        self._deactivate_channels(principal, number)
        released = self._save(principal, number, state=NumberState.RELEASED)
        self._audit(
            principal, released, ConnectionEventType.NUMBER_RELEASED, approval_id=str(approval_id)
        )
        return released

    # ------------------------------------------------------------------ reading

    def calls(self, principal: TenantPrincipal, limit: int = 50) -> list[CallSession]:
        """Call records: people of the tenant only (no agent has a tool that reads them)."""
        if principal.tenant.role not in (TenantRole.OWNER, TenantRole.MEMBER):
            raise PermissionDeniedError
        return self._repo.list_calls(principal, limit)
