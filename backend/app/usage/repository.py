# ruff: noqa: E501
"""Append-only usage storage, tenant scoped. There is no update and no delete: a correction is a new
record. ``InMemoryRepository`` is for tests; the real one is ``app.usage.postgres``."""

import threading
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol
from uuid import UUID, uuid4

from app.core.security.contracts import TenantPrincipal
from app.memory.repository import ClaimFence, StaleClaimError
from app.usage.budgets import (
    BudgetLimit,
    BudgetScope,
    Reservation,
    ReservationRequest,
    ReservationStatus,
    ReserveResult,
    denied,
    validate_budget,
    validate_settlement,
)
from app.usage.models import (
    Category,
    CostTotal,
    SummaryRow,
    UsageCreate,
    UsageEstimate,
    UsageFilter,
    UsageRecord,
)


class UsageRepository(Protocol):
    def insert(
        self, principal: TenantPrincipal, data: UsageCreate, fence: ClaimFence | None
    ) -> tuple[UsageRecord, bool] | None:
        """Store the record, or return the one already stored under the same idempotency key
        (``created`` False). With a ``fence`` the claim is checked in the same transaction as the
        insert; None means the claim is no longer held and nothing was written."""
        ...

    def get(self, principal: TenantPrincipal, usage_id: UUID) -> UsageRecord | None: ...

    def list_records(self, principal: TenantPrincipal, flt: UsageFilter) -> list[UsageRecord]:
        """Newest first."""
        ...

    def insert_estimate(
        self,
        principal: TenantPrincipal,
        usage_id: UUID,
        *,
        amount: Decimal,
        currency: str,
        unit_price: Decimal,
        pricing_version: str,
        pricing_source: str,
    ) -> tuple[UsageEstimate, bool]:
        """One estimate per (record, price-book version): repeating it returns the stored one."""
        ...

    def list_estimates(self, principal: TenantPrincipal, usage_id: UUID) -> list[UsageEstimate]: ...

    def summarize(
        self, principal: TenantPrincipal, flt: UsageFilter, group_by: tuple[str, ...]
    ) -> list[SummaryRow]: ...

    def set_budget(
        self,
        principal: TenantPrincipal,
        scope: BudgetScope,
        agent_id: UUID | None,
        token_limit: int | None,
    ) -> None:
        """Set (or, with ``None``, remove) the tenant or agent token limit. ``ValueError`` for a
        scope/agent mismatch or a limit outside 1..10**12."""
        ...

    def list_budgets(self, principal: TenantPrincipal) -> list[BudgetLimit]: ...

    def reserve(
        self,
        principal: TenantPrincipal,
        request: ReservationRequest,
        fence: ClaimFence | None = None,
    ) -> ReserveResult:
        """Atomically hold ``request.tokens`` against every applicable scope (agent, tenant,
        platform): nothing is written unless all of them have room. A stale ``fence`` raises
        ``StaleClaimError``; a key already reserved is replayed whatever its status."""
        ...

    def commit(
        self, principal: TenantPrincipal, key: str, actual_tokens: int
    ) -> Reservation | None:
        """``reserved`` becomes ``committed``; any other status is returned unchanged; an unknown key
        (or another tenant's) is None."""
        ...

    def release(
        self, principal: TenantPrincipal, key: str, reason: str = "released"
    ) -> Reservation | None:
        """``reserved`` becomes ``released``; any other status is returned unchanged."""
        ...

    def recover_abandoned(self, principal: TenantPrincipal) -> int:
        """Release this tenant's ``reserved`` rows that have expired; returns how many."""
        ...


class InMemoryRepository:
    def __init__(
        self,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        claim_check: Callable[[TenantPrincipal, ClaimFence], bool] | None = None,
    ) -> None:
        self._clock = clock
        self._claim_check = claim_check
        self._lock = threading.Lock()
        self._records: list[UsageRecord] = []
        self._estimates: list[UsageEstimate] = []
        self._budgets: dict[tuple[UUID, BudgetScope, UUID | None], int] = {}
        self._reservations: dict[tuple[UUID, str], Reservation] = {}
        self._platform = [0, 0]  # reserved, used: one aggregate for every tenant, as in PostgreSQL

    def insert(
        self, principal: TenantPrincipal, data: UsageCreate, fence: ClaimFence | None
    ) -> tuple[UsageRecord, bool] | None:
        tenant, now = principal.tenant.tenant_id, self._clock()
        with self._lock:
            # shortcut: the double checks the claim at the instant of the insert under its own lock;
            # only the PostgreSQL repository holds the task row locked. No checker: fail closed.
            if fence is not None and (
                self._claim_check is None or not self._claim_check(principal, fence)
            ):
                return None
            existing = next(
                (
                    r
                    for r in self._records
                    if r.tenant_id == tenant and r.idempotency_key == data.idempotency_key
                ),
                None,
            )
            if existing is not None:
                return existing, False
            record = UsageRecord(
                id=uuid4(), tenant_id=tenant, category=data.category, resource_id=data.resource_id,
                provider=data.provider, quantity=data.quantity, unit=data.unit,
                measurement=data.measurement, source=data.source, idempotency_key=data.idempotency_key,
                occurred_at=data.occurred_at or now, task_id=data.task_id, step_id=data.step_id,
                execution_id=data.execution_id, agent_id=data.agent_id, agent_version=data.agent_version,
                cost_amount=data.cost_amount, currency=data.currency,
                cost_basis="actual" if data.cost_amount is not None else None,
                corrects_usage_id=data.corrects_usage_id, provenance=dict(data.provenance),
                created_by=principal.user_id, created_at=now,
            )  # fmt: skip
            self._records.append(record)
            return record, True

    def get(self, principal: TenantPrincipal, usage_id: UUID) -> UsageRecord | None:
        tenant = principal.tenant.tenant_id
        return next((r for r in self._records if r.tenant_id == tenant and r.id == usage_id), None)

    def _filtered(self, principal: TenantPrincipal, flt: UsageFilter) -> list[UsageRecord]:
        tenant = principal.tenant.tenant_id
        out = []
        for r in self._records:
            if r.tenant_id != tenant:
                continue
            if flt.task_id is not None and r.task_id != flt.task_id:
                continue
            if flt.agent_id is not None and r.agent_id != flt.agent_id:
                continue
            if flt.agent_version is not None and r.agent_version != flt.agent_version:
                continue
            if flt.category is not None and r.category is not flt.category:
                continue
            if flt.provider is not None and r.provider != flt.provider:
                continue
            if flt.since is not None and r.occurred_at < flt.since:
                continue
            if flt.until is not None and r.occurred_at >= flt.until:
                continue
            out.append(r)
        return out

    def list_records(self, principal: TenantPrincipal, flt: UsageFilter) -> list[UsageRecord]:
        rows = sorted(
            self._filtered(principal, flt),
            key=lambda r: (r.occurred_at, r.created_at),
            reverse=True,
        )
        return rows[: flt.limit]

    def insert_estimate(
        self,
        principal: TenantPrincipal,
        usage_id: UUID,
        *,
        amount: Decimal,
        currency: str,
        unit_price: Decimal,
        pricing_version: str,
        pricing_source: str,
    ) -> tuple[UsageEstimate, bool]:
        tenant = principal.tenant.tenant_id
        with self._lock:
            for e in self._estimates:
                if (
                    e.tenant_id == tenant
                    and e.usage_id == usage_id
                    and e.pricing_version == pricing_version
                ):
                    return e, False
            made = UsageEstimate(
                seq=len(self._estimates) + 1, tenant_id=tenant, usage_id=usage_id, amount=amount,
                currency=currency, unit_price=unit_price, pricing_version=pricing_version,
                pricing_source=pricing_source, created_at=self._clock(),
            )  # fmt: skip
            self._estimates.append(made)
            return made, True

    def list_estimates(self, principal: TenantPrincipal, usage_id: UUID) -> list[UsageEstimate]:
        tenant = principal.tenant.tenant_id
        rows = [e for e in self._estimates if e.tenant_id == tenant and e.usage_id == usage_id]
        return sorted(rows, key=lambda e: e.seq)

    def _latest(self, tenant: UUID, usage_id: UUID) -> UsageEstimate | None:
        mine = [e for e in self._estimates if e.tenant_id == tenant and e.usage_id == usage_id]
        return max(mine, key=lambda e: e.seq) if mine else None

    def summarize(
        self, principal: TenantPrincipal, flt: UsageFilter, group_by: tuple[str, ...]
    ) -> list[SummaryRow]:
        tenant = principal.tenant.tenant_id
        buckets: dict[tuple[Any, ...], list[UsageRecord]] = defaultdict(list)
        for r in self._filtered(principal, flt):
            key = (r.category, r.unit, *(_text(getattr(r, g)) for g in group_by))
            buckets[key].append(r)
        out: list[SummaryRow] = []
        for key, rows in sorted(buckets.items(), key=lambda kv: tuple(str(x) for x in kv[0])):
            totals: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
            unpriced = 0
            for r in rows:
                latest = self._latest(tenant, r.id)
                if r.cost_amount is not None and r.currency is not None:
                    totals[("actual", r.currency)] += r.cost_amount
                elif latest is not None:
                    totals[("estimated", latest.currency)] += latest.amount
                else:
                    unpriced += 1
            out.append(
                SummaryRow(
                    category=rows[0].category, unit=rows[0].unit, group=dict(zip(group_by, key[2:], strict=True)),
                    records=len(rows), quantity=sum((r.quantity for r in rows), Decimal(0)),
                    unpriced_records=unpriced,
                    costs=[CostTotal(basis=b, currency=c, amount=a) for (b, c), a in sorted(totals.items())],
                )
            )  # fmt: skip
        return out

    # ---- token budgets (one lock makes every method atomic, as one transaction does in PostgreSQL)

    def set_budget(
        self,
        principal: TenantPrincipal,
        scope: BudgetScope,
        agent_id: UUID | None,
        token_limit: int | None,
    ) -> None:
        validate_budget(scope, agent_id, token_limit)
        slot = (principal.tenant.tenant_id, scope, agent_id)
        with self._lock:
            if token_limit is None:
                self._budgets.pop(slot, None)
            else:
                self._budgets[slot] = token_limit

    def list_budgets(self, principal: TenantPrincipal) -> list[BudgetLimit]:
        tenant = principal.tenant.tenant_id
        with self._lock:
            mine = [(s, a, n) for (t, s, a), n in self._budgets.items() if t == tenant]
        mine.sort(key=lambda b: (b[0].value, str(b[1])))
        return [BudgetLimit(scope=s, agent_id=a, token_limit=n) for s, a, n in mine]

    def _used(self, tenant: UUID, agent_id: UUID | None) -> int:
        tokens = (Category.MODEL_INPUT_TOKENS, Category.MODEL_OUTPUT_TOKENS)
        total = sum(
            (
                r.quantity
                for r in self._records
                if r.tenant_id == tenant
                and r.category in tokens
                and (agent_id is None or r.agent_id == agent_id)
            ),
            Decimal(0),
        )
        return max(0, int(total))

    def _reserved(self, tenant: UUID, agent_id: UUID | None, now: datetime) -> int:
        return sum(
            r.tokens
            for r in self._reservations.values()
            if r.tenant_id == tenant
            and r.status is ReservationStatus.RESERVED
            and r.expires_at > now
            and (agent_id is None or r.agent_id == agent_id)
        )

    def reserve(
        self,
        principal: TenantPrincipal,
        request: ReservationRequest,
        fence: ClaimFence | None = None,
    ) -> ReserveResult:
        tenant, now = principal.tenant.tenant_id, self._clock()
        with self._lock:
            if fence is not None and (
                self._claim_check is None or not self._claim_check(principal, fence)
            ):
                raise StaleClaimError
            existing = self._reservations.get((tenant, request.key))
            if existing is not None:
                return ReserveResult(budgeted=True, reservation=existing, replayed=True)
            scopes = (
                (BudgetScope.AGENT, request.agent_id),
                (BudgetScope.TENANT, None),
            )
            limits = [(s, a, self._budgets.get((tenant, s, a))) for s, a in scopes]
            if request.platform_limit is None and all(n is None for _, _, n in limits):
                return ReserveResult(budgeted=False)
            for scope, agent, limit in limits:
                if limit is None:
                    continue
                used, held = self._used(tenant, agent), self._reserved(tenant, agent, now)
                if used + held + request.tokens > limit:
                    return ReserveResult(
                        budgeted=True, denied=denied(scope, limit, used, held, request.tokens)
                    )
            platform = request.platform_limit is not None
            if request.platform_limit is not None:
                held, used = self._platform
                if used + held + request.tokens > request.platform_limit:
                    return ReserveResult(
                        budgeted=True,
                        denied=denied(
                            BudgetScope.PLATFORM, request.platform_limit, used, held, request.tokens
                        ),
                    )
                self._platform[0] += request.tokens
            reservation = Reservation(
                id=uuid4(), tenant_id=tenant, key=request.key, task_id=request.task_id,
                agent_id=request.agent_id, tokens=request.tokens, status=ReservationStatus.RESERVED,
                platform=platform, created_at=now,
                expires_at=now + timedelta(seconds=request.ttl_seconds),
            )  # fmt: skip
            self._reservations[(tenant, request.key)] = reservation
            return ReserveResult(budgeted=True, reservation=reservation)

    def _settle(
        self, tenant: UUID, key: str, status: ReservationStatus, **fields: Any
    ) -> Reservation | None:
        """Move a ``reserved`` row to ``status`` (caller holds the lock); anything else is returned
        unchanged. The platform counter follows the row."""
        found = self._reservations.get((tenant, key))
        if (
            found is not None
            and status is ReservationStatus.COMMITTED
            and found.status is ReservationStatus.RELEASED
            and found.release_reason == "abandoned"
        ):  # recovered while the call ran: the spend counts, the hold was already given back
            late = found.model_copy(
                update={"status": status, "settled_at": self._clock(), **fields}
            )
            self._reservations[(tenant, key)] = late
            if found.platform:
                self._platform[1] += fields.get("actual_tokens") or 0
            return late
        if found is None or found.status is not ReservationStatus.RESERVED:
            return found
        settled = found.model_copy(update={"status": status, "settled_at": self._clock(), **fields})
        self._reservations[(tenant, key)] = settled
        if found.platform:
            self._platform[0] = max(0, self._platform[0] - found.tokens)
            self._platform[1] += fields.get("actual_tokens") or 0
        return settled

    def commit(
        self, principal: TenantPrincipal, key: str, actual_tokens: int
    ) -> Reservation | None:
        validate_settlement(key, actual_tokens, None)
        with self._lock:
            return self._settle(
                principal.tenant.tenant_id,
                key,
                ReservationStatus.COMMITTED,
                actual_tokens=actual_tokens,
            )

    def release(
        self, principal: TenantPrincipal, key: str, reason: str = "released"
    ) -> Reservation | None:
        validate_settlement(key, None, reason)
        with self._lock:
            return self._settle(
                principal.tenant.tenant_id, key, ReservationStatus.RELEASED, release_reason=reason
            )

    def recover_abandoned(self, principal: TenantPrincipal) -> int:
        tenant, now = principal.tenant.tenant_id, self._clock()
        with self._lock:
            due = [
                k
                for (t, k), r in self._reservations.items()
                if t == tenant and r.status is ReservationStatus.RESERVED and r.expires_at <= now
            ]
            for key in due:
                self._settle(tenant, key, ReservationStatus.RELEASED, release_reason="abandoned")
            return len(due)


def _text(value: Any) -> str | None:
    return None if value is None else str(value)
