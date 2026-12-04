# ruff: noqa: E501 - prose docstring
"""S4-T21: the unattended email step. For one tenant, on every scheduled pass:

1. pull each ACTIVE planner-owned (Agent Identity) mailbox, at most once per ``pull_seconds`` and never twice at
   once, through the SAME ``ChannelService.sync_inbound`` the owner's sync route calls (so the stored events,
   duplicates and credentials follow the existing rules; nothing here reads a message);
2. run ONE ``DraftPlanner.sweep`` that respects each event's backoff, so an event blocked earlier (no grant, no
   agent yet) is re-driven once its backoff is due, with no new email and no manual call.

There is no new storage, routing or planning code. A failed pull is counted and the mailbox waits for its
interval again (no hammering); planning still runs. Infrastructure outages propagate so the worker rests the tenant.

shortcut: the no-overlap guard and the pull schedule live in this process's memory. One worker process per
deployment is the supported shape; a second process could repeat a provider read, never an event or a task
(event ids and the task idempotency key make a repeat harmless). Upgrade to a database lease if several workers run."""

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from app.comms.inbound import DraftPlanner, DraftSweep
from app.comms.models import ChannelStatus, EventOwner, event_owner
from app.comms.repository import ChannelRepository
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError
from app.core.security.service_identity import ServicePrincipal
from app.skills.errors import ConflictError, UpstreamError

logger = logging.getLogger("nexoro.inbound.automation")

DEFAULT_PULL_SECONDS = 60.0
_PULL_ERRORS = (UpstreamError, ConflictError, TenantNotFoundError, PermissionDeniedError)


class MailboxPuller(Protocol):
    def pull_for_service(
        self, service: ServicePrincipal, channel_id: UUID, limit: int = 50
    ) -> dict[str, int]: ...


@dataclass
class AutomationResult:
    pulled: int = 0  # mailboxes pulled this step
    stored: int = 0  # new events they stored
    failed: int = 0  # pulls that failed (counted, never retried before the interval)
    refused: bool = False  # the principal may not manage mailboxes: nothing was pulled or planned
    sweep: DraftSweep = field(default_factory=DraftSweep)

    @property
    def planned(self) -> int:
        return self.sweep.routed


class MailboxAutomation:
    def __init__(
        self,
        channels: ChannelRepository,
        service: MailboxPuller,
        planner: DraftPlanner,
        *,
        pull_seconds: float = DEFAULT_PULL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if pull_seconds <= 0:
            raise ValueError("the pull interval must be positive")
        self._channels = channels
        self._service = service
        self._planner = planner
        self._interval = pull_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._busy: set[UUID] = set()
        self._due: dict[UUID, float] = {}

    def _enter(self, channel: UUID) -> bool:
        """True when this channel is due and no pull of it is running; the next due time is set BEFORE the
        pull, so a failure waits the full interval as well."""
        with self._lock:
            now = self._clock()
            if channel in self._busy or self._due.get(channel, 0.0) > now:
                return False
            self._busy.add(channel)
            self._due[channel] = now + self._interval
            return True

    def _leave(self, channel: UUID) -> None:
        with self._lock:
            self._busy.discard(channel)

    def run(self, service: ServicePrincipal) -> AutomationResult:
        """One step for this tenant's verified service identity (a viewer: only the two narrow service paths)."""
        result = AutomationResult()
        principal = service.principal
        for channel in self._channels.list_channels(principal):
            if (
                channel.status is not ChannelStatus.ACTIVE
                or event_owner(channel.provider) is not EventOwner.PLANNER
                or not self._enter(channel.id)
            ):
                continue
            try:
                stored = self._service.pull_for_service(service, channel.id)["stored"]
            except _PULL_ERRORS:
                result.failed += 1
                logger.warning("mailbox pull failed for one channel (details withheld)")
            else:
                result.pulled += 1
                result.stored += stored
            finally:
                self._leave(channel.id)
        try:
            result.sweep = self._planner.sweep(principal, ignore_backoff=False, service=service)
        except PermissionDeniedError:
            result.refused = (
                True  # a read the identity may not make: nothing was marked, fix the configuration
            )
            logger.warning(
                "mailbox planning refused for one tenant (a service read is not permitted)"
            )
        return result
