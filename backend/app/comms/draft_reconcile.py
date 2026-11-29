# ruff: noqa: E501 - prose docstrings
"""Owner-run reconciliation of a draft Nexoro may have created but never recorded.

ONE read-only provider request (list the mailbox, keep outbound drafts' ids, threads and times), then the
pure decision in ``app.comms.drafts.reconcile``. Nothing is created, edited, deleted or sent; the only
write is the ledger row, and only when the owner confirms the exact draft id the lookup proposed."""

from datetime import datetime
from uuid import UUID

from app.comms.drafts import (
    DraftLedger,
    DraftState,
    ProviderDraft,
    Reconciliation,
    reconcile,
)
from app.comms.repository import ChannelRepository
from app.connectors import agentidentity
from app.connectors.crypto import CredentialError
from app.connectors.models import ExecutionStatus
from app.connectors.provider import ProviderError, ToolRegistry
from app.connectors.repository import ConnectorRepository
from app.connectors.service import ConnectionService
from app.core.security.contracts import PermissionDeniedError, TenantPrincipal, TenantRole
from app.tasks.service import TaskService


class DraftReconciler:
    def __init__(
        self,
        channels: ChannelRepository,
        ledger: DraftLedger,
        connections: ConnectionService,
        connectors: ConnectorRepository,
        registry: ToolRegistry,
        tasks: TaskService,
    ) -> None:
        self._channels = channels
        self._ledger = ledger
        self._connections = connections
        self._connectors = connectors
        self._registry = registry
        self._tasks = tasks

    def run(
        self,
        principal: TenantPrincipal,
        *,
        event_id: UUID,
        task_id: UUID,
        confirm: str | None = None,
    ) -> Reconciliation:
        if principal.tenant.role is not TenantRole.OWNER:
            raise PermissionDeniedError  # a person decides: owners only
        event = self._channels.get_event(principal, event_id)
        channel = self._channels.get_channel(principal, event.channel_id) if event else None
        provider = self._registry.provider(channel.provider) if channel else None
        if (
            event is None
            or channel is None
            or not isinstance(provider, agentidentity.AgentIdentityProvider)
        ):
            return Reconciliation("refused", reason="event_or_channel_unavailable")
        task = self._tasks.get(principal, task_id)
        evidence = self._evidence_at(principal, event_id, task_id)
        if evidence is None:
            return Reconciliation("refused", reason="no_evidence_of_an_attempt")
        connection = self._connections.get(principal, channel.connection_id)
        try:
            key = self._connections.access_token(principal, connection)
            found = provider.list_drafts(key, channel.external_id)  # the ONE read-only request
        except (CredentialError, ProviderError):
            return Reconciliation("refused", reason="provider_lookup_failed")
        drafts = [ProviderDraft(d["id"], d["thread_id"], d["created_at"]) for d in found]
        return reconcile(
            self._ledger, self._channels, principal, event_id=event_id, mailbox_drafts=drafts,
            task=task, evidence_at=evidence, confirm=confirm,
        )  # fmt: skip

    def _evidence_at(
        self, principal: TenantPrincipal, event_id: UUID, task_id: UUID
    ) -> datetime | None:
        """When Nexoro's own attempt ran: the ledger row of an attempt that never finished, or the
        recorded execution of the draft tool for this task."""
        row = self._ledger.get(principal, event_id)
        if row is not None and row.state in (DraftState.CREATING, DraftState.UNCERTAIN):
            return row.updated_at
        executions = self._connectors.list_executions(
            principal, tool_id=agentidentity.DRAFT, agent_id=None, task_id=task_id,
            connection_id=None, limit=5,
        )  # fmt: skip
        done = [e for e in executions if e.status is ExecutionStatus.SUCCEEDED]
        return done[0].created_at if len(done) == 1 else None  # exactly one: else it is not proof
