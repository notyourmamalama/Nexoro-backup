# ruff: noqa: E501 - prose docstring
"""The scheduled inbound-event worker: it only DRIVES the existing ``InboundRouter.sweep``.

One pass walks the tenants that have a configured service identity, one at a time:

- the identity is resolved afresh through the verified directory lookup (``ServiceIdentities``), so a
  deactivated user, a revoked membership or a changed role stops that tenant at once; a tenant with
  no valid identity is skipped and rests;
- ``InboundRouter.sweep`` leases a bounded batch of ELIGIBLE events for THAT tenant (the database
  gives each worker different events), routes them, and records the outcome; a failing tenant is
  isolated: it rests for a backoff and the pass continues with the others;
- a stop request is checked between tenants and between events; the batch in hand is finished or its
  unprocessed leases released, so a shutdown leaves nothing stuck.

There is no second routing implementation here and no new database access: pacing, isolation and
shutdown only. Crash recovery is the lease's job (it lapses and the events return to the pool)."""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import UUID

from app import telemetry
from app.comms.automation import MailboxAutomation
from app.comms.gmail_sync import GmailSync
from app.comms.inbound import LEASE_SECONDS, InboundRouter, RouteResult
from app.comms.models import EventStatus
from app.comms.replies import ReplyService
from app.core.security.infrastructure import InfrastructureUnavailableError
from app.core.security.service_identity import ServiceIdentities

logger = logging.getLogger("nexoro.inbound.worker")

DEFAULT_BATCH = 20
DEFAULT_TENANT_REST_SECONDS = 60.0


@dataclass
class TenantSweep:
    tenant_id: UUID
    outcome: str  # swept, skipped, resting, error, held
    reason: str | None = None
    results: list[RouteResult] = field(default_factory=list)
    proposals: int = 0  # replies made reviewable this pass
    outcomes: int = 0  # send outcomes recorded this pass
    pulled: int = 0  # mailboxes pulled this pass (S4-T21)
    planned: int = 0  # emails that got their pending draft task this pass

    def count(self, status: EventStatus) -> int:
        return sum(1 for r in self.results if r.status is status)


class InboundWorker:
    def __init__(
        self,
        identities: ServiceIdentities,
        router: InboundRouter,
        *,
        worker: str,
        batch: int = DEFAULT_BATCH,
        lease_seconds: int = LEASE_SECONDS,
        rest_seconds: float = DEFAULT_TENANT_REST_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        replies: ReplyService | None = None,
        gmail: GmailSync | None = None,
        mailbox: MailboxAutomation | None = None,
    ) -> None:
        if not worker or batch < 1 or lease_seconds < 1:
            raise ValueError("a worker name, a positive batch and a positive lease are required")
        self._identities = identities
        self._replies = replies
        self._gmail = gmail
        self._mailbox = mailbox
        self._router = router
        self._worker = worker
        self._batch = batch
        self._lease = lease_seconds
        self._rest = rest_seconds
        self._clock = clock
        self._resting: dict[UUID, float] = {}

    def run_pass(self, should_stop: Callable[[], bool] = lambda: False) -> list[TenantSweep]:
        out: list[TenantSweep] = []
        for tenant in self._identities.tenants():
            if should_stop():
                break
            out.append(self._tenant(tenant, should_stop))
        return out

    def _tenant(self, tenant: UUID, should_stop: Callable[[], bool]) -> TenantSweep:
        if self._clock() < self._resting.get(tenant, 0.0):
            return TenantSweep(tenant, "resting")
        service = self._identities.resolve(tenant)
        if service is None:
            return self._rested(tenant, "skipped", "identity_unavailable")
        try:
            if (
                why := self._router.held(service)
            ) is not None:  # S5-T11: no pull, plan, route or send
                return TenantSweep(
                    tenant, "held", why
                )  # not rested: the resume takes effect at once
        except InfrastructureUnavailableError as error:
            return self._rested(tenant, "error", error.reason.value)
        if self._gmail is not None and not should_stop():
            try:  # keep Gmail push watches alive (Google expires them within 7 days) and poll for lost pushes
                self._gmail.renew_due(service)
                self._gmail.reconcile_due(service)
            except Exception:  # renewal never breaks event routing; no detail is kept
                logger.warning("gmail watch renewal error for one tenant (details withheld)")
        try:
            results = self._router.sweep(
                service,
                self._batch,
                worker=self._worker,
                lease_seconds=self._lease,
                should_stop=should_stop,
            )
        except InfrastructureUnavailableError as error:  # context rejected, database down...
            return self._rested(tenant, "error", error.reason.value)
        except Exception:  # one tenant's bug must not stop the others; no detail is kept
            logger.warning("inbound sweep error for one tenant (details withheld)")
            return self._rested(tenant, "error", "error")
        for result in results:
            telemetry.count("nexoro.inbound.events", outcome=result.status.value)
        sweep = TenantSweep(tenant, "swept", results=results)
        if self._mailbox is not None and not should_stop():
            try:  # pull the Agent Identity mailboxes and plan their emails, with no manual sync call
                step = self._mailbox.run(service)
                sweep.pulled, sweep.planned = step.pulled, step.planned
            except InfrastructureUnavailableError as error:
                return self._rested(tenant, "error", error.reason.value)
            except Exception:  # the email step never breaks event routing; no detail is kept
                logger.warning("mailbox automation error for one tenant (details withheld)")
        if self._replies is not None and not should_stop():
            try:  # make proposed replies reviewable, then record what became of the send tasks
                sweep.proposals = len(self._replies.collect(service))
                sweep.outcomes = self._replies.sync(service)
            except InfrastructureUnavailableError as error:
                return self._rested(tenant, "error", error.reason.value)
            except Exception:  # replies never break event routing; no detail is kept
                logger.warning("reply collection error for one tenant (details withheld)")
        return sweep

    def _rested(self, tenant: UUID, outcome: str, reason: str) -> TenantSweep:
        self._resting[tenant] = self._clock() + self._rest
        return TenantSweep(tenant, outcome, reason)
