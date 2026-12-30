"""The thin unattended dispatcher: one tenant identity at a time, then the existing ``TaskRunner``.

Approved design (one service identity per opted-in tenant on the EXISTING signed tenant context):

- A ``Target`` is ``(tenant_id, service_user_id)``. A ``TargetSource`` lists them; the registry-only
  database source is NOT built yet (see below), so today there is only ``StaticTargetSource``, an
  explicit TEST allow-list.
- For each target the dispatcher resolves the identity through the existing directories (a verified
  lookup, not an assertion): the user must be active and not a platform admin, the membership must
  be active, belong to THAT tenant, and be exactly ``member``. Anything else skips the tenant.
- It then calls ``TaskRunner.run_once`` with a ``TenantPrincipal`` for that one pair. Every
  repository call signs a fresh transaction-bound tenant context with the dispatcher's own key, so
  RLS isolates the tenant exactly as for an API call and revocation, suspension or deactivation is
  rejected by the database at the next transaction. No user-less context exists or is created here.

Per-tenant isolation of failures: a rejected context, a forbidden action or any error puts only that
tenant into backoff; the pass continues with the others. Two dispatchers may run at once: the claim
(``SKIP LOCKED``) hands each task to one of them and every later write is fenced by attempt and
worker name, so give each dispatcher a distinct ``worker`` name.

Not built, blocked by recorded approval procedures (see the task report): the registry table, the
discovery function and its two database roles (T9 hook approvals pin the exact role set) and the
platform-admin provisioning path (no ``platform_admin`` context, admin functions or ``audit_logs``
exist yet). Unattended use stays TEST-only with synthetic data.
"""

import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from uuid import UUID

from app.core.security.contracts import (
    MembershipDirectory,
    PermissionDeniedError,
    TenantPrincipal,
    TenantRole,
    UserDirectory,
)
from app.core.security.infrastructure import (
    InfrastructureReason,
    InfrastructureUnavailableError,
)
from app.db.errors import DatabaseConfigError
from app.execution.runner import RunReport, TaskRunner

logger = logging.getLogger("nexoro.dispatcher")

TARGETS_VARIABLE = "NEXORO_DISPATCH_TARGETS"  # TEST allow-list: "tenant:user,tenant:user"
DEFAULT_MAX_RUNS = 3
DEFAULT_BACKOFF_SECONDS = 300.0


@dataclass(frozen=True, slots=True)
class Target:
    tenant_id: UUID
    service_user_id: UUID


class TargetSource:
    def targets(self) -> Sequence[Target]:  # pragma: no cover - interface
        raise NotImplementedError


class StaticTargetSource(TargetSource):
    def __init__(self, targets: Sequence[Target]) -> None:
        self._targets = tuple(targets)

    def targets(self) -> Sequence[Target]:
        return self._targets

    @classmethod
    def from_environ(cls, environ: Mapping[str, str]) -> "StaticTargetSource":
        """``tenant:user,...`` with strict UUIDs; a malformed entry fails the whole list, naming
        the variable and never the value."""
        raw = environ.get(TARGETS_VARIABLE, "")
        found: list[Target] = []
        for entry in (e.strip() for e in raw.split(",") if e.strip()):
            tenant, _, user = entry.partition(":")
            try:
                found.append(Target(UUID(tenant), UUID(user)))
            except ValueError:
                raise DatabaseConfigError(f"{TARGETS_VARIABLE} has a malformed entry") from None
        return cls(found)


@dataclass
class TenantResult:
    tenant_id: UUID
    outcome: str  # ran, idle, skipped, backoff
    reason: str | None = None
    reports: list[RunReport] = field(default_factory=list)


class Dispatcher:
    def __init__(
        self,
        source: TargetSource,
        users: UserDirectory,
        memberships: MembershipDirectory,
        runner: TaskRunner,
        *,
        worker: str,
        max_runs_per_tenant: int = DEFAULT_MAX_RUNS,
        backoff_seconds: float = DEFAULT_BACKOFF_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        files: Callable[[TenantPrincipal], int] | None = None,
        look: Callable[[TenantPrincipal], None] | None = None,
    ) -> None:
        if not worker or max_runs_per_tenant < 1:
            raise ValueError("a worker name and at least one run per tenant are required")
        self._source = source
        self._users = users
        self._memberships = memberships
        self._runner = runner
        self._worker = worker
        self._max_runs = max_runs_per_tenant
        self._backoff = backoff_seconds
        self._clock = clock
        self._resting: dict[UUID, float] = {}  # tenant -> not before
        self._files = files  # extracts the text of uploaded files for one tenant; returns how many
        self._look = look  # reads one tenant's waiting tasks for the queue alert, before any run

    # ------------------------------------------------------------------ one pass

    def run_pass(self, should_stop: Callable[[], bool] = lambda: False) -> list[TenantResult]:
        """One pass over the targets. ``should_stop`` is checked between tenants and between runs,
        so a shutdown request waits for the run in progress and nothing more."""
        targets = list(self._source.targets())
        refused = self._ambiguous(targets)
        results: list[TenantResult] = []
        for target in targets:
            if should_stop():
                break
            if target.tenant_id in refused or target.service_user_id in refused:
                results.append(TenantResult(target.tenant_id, "skipped", "ambiguous_target"))
            else:
                results.append(self._tenant(target, should_stop))
        return results

    @staticmethod
    def _ambiguous(targets: Sequence[Target]) -> set[UUID]:
        """A tenant listed twice, or ONE service user listed for several tenants, would be a
        cross-tenant identity: every such entry is refused, whichever comes first."""
        tenants: dict[UUID, int] = {}
        users: dict[UUID, int] = {}
        for t in targets:
            tenants[t.tenant_id] = tenants.get(t.tenant_id, 0) + 1
            users[t.service_user_id] = users.get(t.service_user_id, 0) + 1
        return {k for k, n in tenants.items() if n > 1} | {k for k, n in users.items() if n > 1}

    def _tenant(
        self, target: Target, should_stop: Callable[[], bool] = lambda: False
    ) -> TenantResult:
        tenant = target.tenant_id
        if self._clock() < self._resting.get(tenant, 0.0):
            return TenantResult(tenant, "backoff", "resting")
        try:
            principal = self._identity(target)
            if isinstance(principal, str):
                self._drop(tenant)
                return self._rest(tenant, "skipped", principal)
            if self._look is not None:
                self._look(principal)
            self._sweep(principal)
            processed = self._files(principal) if self._files is not None else 0
            reports: list[RunReport] = []
            for _ in range(self._max_runs):
                if should_stop():
                    break
                report = self._runner.run_once(principal, self._worker)
                if report.outcome == "idle":
                    break
                reports.append(report)
            return TenantResult(tenant, "ran" if reports or processed else "idle", reports=reports)
        except InfrastructureUnavailableError as error:  # context rejected, database down...
            if error.reason is InfrastructureReason.PRINCIPAL_REJECTED:  # suspended, not an outage
                self._drop(tenant)
            return self._rest(tenant, "backoff", error.reason.value)
        except PermissionDeniedError:
            return self._rest(tenant, "backoff", "forbidden")
        except Exception:  # one tenant's bug must not stop the others; no detail is kept
            logger.warning("dispatch error for one tenant (details withheld)")
            return self._rest(tenant, "backoff", "error")

    def unusable_targets(self) -> list[UUID]:
        """Tenants whose service identity does not resolve to a usable principal right now (inactive
        user, wrong membership or role, a target listed twice). Resolving goes through the database
        under the dispatcher's signing key, so a key the database does not accept shows up here, not
        as silent resting at run time. A database outage raises (the caller reports not ready)."""
        targets = list(self._source.targets())
        ambiguous = self._ambiguous(targets)
        bad = [
            t.tenant_id
            for t in targets
            if t.tenant_id in ambiguous or t.service_user_id in ambiguous
        ]
        bad += [
            t.tenant_id
            for t in targets
            if t.tenant_id not in bad and isinstance(self._identity(t), str)
        ]
        return bad

    def _sweep(self, principal: TenantPrincipal) -> None:
        """Crash recovery for this tenant before any new work. A failure here never stops the
        pass: the tenant still runs."""
        try:
            self._runner.sweep(principal)
        except InfrastructureUnavailableError:
            raise  # the database is down: the tenant rests, as for any other call
        except Exception:  # noqa: BLE001
            logger.warning("crash recovery failed for one tenant (details withheld)")

    def _drop(self, tenant: UUID) -> None:
        """A tenant that may not be served keeps no machine waiting."""
        try:
            self._runner.drop_tenant(tenant)
        except Exception:  # noqa: BLE001
            logger.warning("dropping one tenant's waiting machines failed (details withheld)")

    def _identity(self, target: Target) -> TenantPrincipal | str:
        """The verified principal for the target, or the fixed reason it is not usable."""
        user = self._users.get_active(target.service_user_id)
        if user is None:
            return "identity_inactive"
        if user.is_platform_admin:
            return "identity_is_admin"  # a service identity is never an administrator
        scope = self._memberships.resolve(target.service_user_id, target.tenant_id)
        if scope is None:
            return "membership_inactive"
        if scope.tenant_id != target.tenant_id:
            return "membership_mismatch"
        if scope.role is not TenantRole.MEMBER:
            return "role_not_member"  # least privilege: neither owner nor viewer
        return TenantPrincipal(user_id=target.service_user_id, tenant=scope)

    def _rest(self, tenant: UUID, outcome: str, reason: str) -> TenantResult:
        self._resting[tenant] = self._clock() + self._backoff
        return TenantResult(tenant, outcome, reason)
