# ruff: noqa: E501
"""Usage accounting for an authorized tenant principal.

WRITING is internal: the task runner and the tool executor call ``record_task_attempt`` and
``record_tool_execution`` after real events. Attribution (tenant, task, agent, pinned agent version,
delegation) is taken from the STORED task and execution records, never from the caller, and a record
that names another agent or tenant is refused. Recording is idempotent by key, so a repeated
persistence attempt is not a second consumption, while a genuinely new attempt or execution has its
own key. Accounting is optional work: callers treat its failure as non-fatal.

READING is for owners and members. Pricing is a separate step (``estimate``): it needs a named price
book, never guesses, never converts currencies, and appends a new estimate instead of changing one."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from app import telemetry
from app.agents.service import MANAGE_ROLES
from app.comms.models import CallSession
from app.connectors.models import Execution, ExecutionStatus
from app.core.security.contracts import (
    PermissionDeniedError,
    TenantNotFoundError,
    TenantPrincipal,
    TenantRole,
)
from app.core.security.service_identity import ServicePrincipal
from app.memory.repository import ClaimFence, StaleClaimError
from app.skills.errors import ConflictError
from app.tasks.models import Task
from app.tasks.repository import TaskRepository
from app.usage.budgets import (
    BudgetLimit,
    BudgetScope,
    Reservation,
    ReservationRequest,
    ReserveResult,
)
from app.usage.models import (
    GROUPS,
    Category,
    Measurement,
    PriceBook,
    PricePoint,
    SummaryRow,
    UsageCreate,
    UsageEstimate,
    UsageFilter,
    UsageRecord,
)
from app.usage.repository import UsageRepository

_SAME = ("category", "task_id", "execution_id", "quantity", "unit", "resource_id")


def task_provenance(task: Task) -> dict[str, str | int | bool]:
    """Where the work came from: enough to see a delegated child's own identity and its parent."""
    out: dict[str, str | int | bool] = {"origin": task.origin.value, "task_depth": task.depth}
    if task.parent_task_id is not None:
        out["parent_task_id"] = str(task.parent_task_id)
    if task.delegated_by_agent_id is not None:
        out["delegated_by_agent_id"] = str(task.delegated_by_agent_id)
    return out


def price_for(book: PriceBook, record: UsageRecord) -> PricePoint | None:
    """The most specific price in the book for this record, or None (no basis: no estimate)."""
    best: tuple[int, PricePoint] | None = None
    for p in book.prices:
        if p.category is not record.category or p.unit != record.unit:
            continue
        if p.provider is not None and p.provider != record.provider:
            continue
        if p.resource_id is not None and p.resource_id != record.resource_id:
            continue
        rank = (p.provider is not None) + (p.resource_id is not None)
        if best is None or rank > best[0]:
            best = (rank, p)
    return best[1] if best else None


class UsageService:
    def __init__(
        self,
        repository: UsageRepository,
        tasks: TaskRepository | None = None,
        price_book: PriceBook | None = None,
    ) -> None:
        # the ONLY source of money: with no book, model calls carry tokens and no cost at all
        self._book = price_book
        self._repo = repository
        self._tasks = tasks

    @staticmethod
    def _require_manage(principal: TenantPrincipal) -> None:
        if principal.tenant.role not in MANAGE_ROLES:
            raise PermissionDeniedError

    # ------------------------------------------------------------------ recording (internal)

    def record(
        self, principal: TenantPrincipal, data: UsageCreate, fence: ClaimFence | None = None
    ) -> tuple[UsageRecord, bool]:
        """Store one measurement. Returns (record, created); ``created`` False means the same
        measurement was already recorded (a repeat), which is not a second consumption. A task
        named in ``data`` must exist in this tenant and supplies the agent and version; an agent
        or version in ``data`` that disagrees with the task is refused."""
        self._require_manage(principal)
        if data.task_id is not None:
            task = self._task(principal, data.task_id)
            if data.agent_id not in (None, task.agent_id) or data.agent_version not in (
                None,
                task.agent_version,
            ):
                raise ConflictError  # usage cannot be attributed to an agent the task does not run as
            data = data.model_copy(
                update={
                    "agent_id": task.agent_id,
                    "agent_version": task.agent_version,
                    "provenance": {**task_provenance(task), **data.provenance},
                }
            )
        stored = self._repo.insert(principal, data, fence)
        if stored is None:
            raise StaleClaimError  # the claim is gone: nothing was written
        record, created = stored
        if not created and any(getattr(record, f) != getattr(data, f) for f in _SAME):
            raise ConflictError  # the key was used for a different measurement
        return record, created

    def _task(self, principal: TenantPrincipal, task_id: UUID) -> Task:
        task = self._tasks.get_task(principal, task_id) if self._tasks else None
        if task is None:
            raise TenantNotFoundError
        return task

    def record_task_attempt(
        self,
        principal: TenantPrincipal,
        task: Task,
        worker: str,
        extra: dict[str, str | int | bool] | None = None,
    ) -> tuple[UsageRecord, bool]:
        """One attempt at running the task, written by the worker that just claimed it. It is
        fenced: a worker that no longer holds this attempt's claim writes nothing. A retry is a new
        attempt with its own key; recording the same attempt again is a no-op."""
        return self.record(
            principal,
            UsageCreate(
                category=Category.TASK_EXECUTION,
                resource_id=None,
                provider=None,
                quantity=Decimal(1),
                unit="attempt",
                source="task_runner",
                idempotency_key=f"task_attempt:{task.id}:{task.attempts}",
                task_id=task.id,
                provenance={"attempt": task.attempts, **(extra or {})},
            ),  # fmt: skip
            ClaimFence(task_id=task.id, worker=worker, attempt=task.attempts),
        )

    def record_tool_execution(
        self, principal: TenantPrincipal, execution: Execution, provider: str | None
    ) -> tuple[UsageRecord, bool] | None:
        """One tool call that reached its provider (succeeded or failed). A call refused before any
        credential was opened consumed nothing and records nothing. The execution id makes it
        idempotent; the same tool called twice is two executions and two records. No cost is
        attached: none of today's providers reports one."""
        if execution.tenant_id != principal.tenant.tenant_id:
            raise TenantNotFoundError
        if execution.status is ExecutionStatus.DENIED:
            return None
        return self.record(
            principal,
            UsageCreate(
                category=Category.TOOL_EXECUTION, resource_id=execution.tool_id, provider=provider, quantity=Decimal(1),
                unit="call", source="tool_executor", idempotency_key=f"tool_execution:{execution.id}",
                task_id=execution.task_id, execution_id=execution.id,
                agent_id=execution.agent_id, occurred_at=execution.created_at,
                provenance={"status": execution.status.value, "tool_version": execution.tool_version, "duration_ms": execution.duration_ms, **({"error_code": execution.error_code} if execution.error_code else {})},
            ),
        )  # fmt: skip

    def record_phone_call(
        self, service: ServicePrincipal, call: CallSession, provider: str
    ) -> None:
        """One inbound call's seconds, once per call record (S4-T19a). Written for the verified
        service identity that received the delivery; no cost is attached: none is reported."""
        if not isinstance(service, ServicePrincipal) or call.duration_seconds is None:
            raise PermissionDeniedError
        if call.tenant_id != service.principal.tenant.tenant_id:
            raise TenantNotFoundError
        self._repo.insert(
            service.principal,
            UsageCreate(
                category=Category.EXTERNAL_API, resource_id="phone.inbound_call", provider=provider,
                quantity=Decimal(call.duration_seconds), unit="second", source="phone_webhook",
                idempotency_key=f"phone_call:{call.id}", occurred_at=call.created_at,
            ),
            None,
        )  # fmt: skip

    def record_model_call(
        self,
        principal: TenantPrincipal,
        task: Task,
        worker: str,
        step_id: UUID,
        turn: int,
        provider: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        alias: str | None = None,
    ) -> None:
        """The tokens ONE model call reported, as ACTUAL records fenced on the live claim, naming
        the provider, the actual model (``resource_id``), the alias asked for and the call's total.
        No cost is attached to the record. With a configured price book an ESTIMATE is stored per
        record; a token kind the book does not price gets none (unknown, never zero)."""
        fence = ClaimFence(task_id=task.id, worker=worker, attempt=task.attempts)
        for category, unit, count in (
            (Category.MODEL_INPUT_TOKENS, "input", input_tokens),
            (Category.MODEL_OUTPUT_TOKENS, "output", output_tokens),
        ):
            recorded = self.record(
                principal,
                UsageCreate(
                    category=category, resource_id=model, provider=provider, quantity=Decimal(count),
                    unit="token", source="task_runner", task_id=task.id, step_id=step_id,
                    idempotency_key=f"model_call:{task.id}:{task.attempts}:{step_id}:{turn}:{unit}",
                    provenance={
                        "attempt": task.attempts, "turn": turn, "input_tokens": input_tokens,
                        "output_tokens": output_tokens, "total_tokens": input_tokens + output_tokens,
                        **({"alias": alias} if alias else {}),
                    },
                ),
                fence,
            )  # fmt: skip
            if self._book is not None:
                stored, _ = recorded
                self.estimate(principal, stored.id, self._book)

    # ------------------------------------------------------------------ token budgets

    def set_token_budget(
        self,
        principal: TenantPrincipal,
        scope: BudgetScope,
        agent_id: UUID | None,
        limit: int | None,
    ) -> None:
        """Set (or, with ``None``, remove) the tenant's or one agent's lifetime token limit. Only an
        owner changes limits; the platform limit is deployment configuration, not a row."""
        if principal.tenant.role is not TenantRole.OWNER:
            raise PermissionDeniedError
        if (scope is BudgetScope.TENANT) != (agent_id is None) or scope not in (
            BudgetScope.TENANT,
            BudgetScope.AGENT,
        ):
            raise ValueError("a tenant budget has no agent; an agent budget needs one")
        self._repo.set_budget(principal, scope, agent_id, limit)

    def token_budgets(self, principal: TenantPrincipal) -> list[BudgetLimit]:
        self._require_manage(principal)
        return self._repo.list_budgets(principal)

    def reserve_tokens(
        self,
        principal: TenantPrincipal,
        request: ReservationRequest,
        fence: ClaimFence | None = None,
    ) -> ReserveResult:
        """RESERVE: atomically against every applicable scope, or a structured denial. Idempotent on
        the request key. With no budget configured anywhere nothing is written."""
        self._require_manage(principal)
        return self._repo.reserve(principal, request, fence)

    def commit_reservation(
        self, principal: TenantPrincipal, key: str, actual_tokens: int
    ) -> Reservation | None:
        """RECONCILE: settle a reservation with the tokens the provider reported. Idempotent."""
        self._require_manage(principal)
        return self._repo.commit(principal, key, actual_tokens)

    def release_reservation(
        self, principal: TenantPrincipal, key: str, reason: str = "released"
    ) -> Reservation | None:
        """RELEASE: give an unused reservation back (a failed or cancelled call). Idempotent."""
        self._require_manage(principal)
        return self._repo.release(principal, key, reason)

    def recover_abandoned(self, principal: TenantPrincipal) -> int:
        """Release this tenant's expired reservations (a worker that died mid-call)."""
        self._require_manage(principal)
        return self._repo.recover_abandoned(principal)

    # ------------------------------------------------------------------ pricing

    def estimate(
        self, principal: TenantPrincipal, usage_id: UUID, book: PriceBook
    ) -> UsageEstimate | None:
        """A cost estimate from a named price book, or None when the book has no price for this
        record (there is no basis, so there is no estimate). Never overwrites: a different book
        version adds another estimate; the same version returns the stored one. A record whose cost
        a provider already reported is not estimated."""
        self._require_manage(principal)
        record = self._repo.get(principal, usage_id)
        if record is None:
            raise TenantNotFoundError
        if record.cost_amount is not None:
            return None
        price = price_for(book, record)
        if price is None:
            return None
        stored, _ = self._repo.insert_estimate(
            principal, record.id, amount=record.quantity * price.unit_price, currency=price.currency,
            unit_price=price.unit_price, pricing_version=book.version, pricing_source=book.source,
        )  # fmt: skip
        return stored

    # ------------------------------------------------------------------ reading

    def list_records(self, principal: TenantPrincipal, flt: UsageFilter) -> list[UsageRecord]:
        self._require_manage(principal)
        return self._repo.list_records(principal, flt)

    def estimates(self, principal: TenantPrincipal, usage_id: UUID) -> list[UsageEstimate]:
        self._require_manage(principal)
        if self._repo.get(principal, usage_id) is None:
            raise TenantNotFoundError
        return self._repo.list_estimates(principal, usage_id)

    def summary(
        self, principal: TenantPrincipal, flt: UsageFilter, group_by: tuple[str, ...] = ()
    ) -> list[SummaryRow]:
        self._require_manage(principal)
        if any(g not in GROUPS for g in group_by) or len(set(group_by)) != len(group_by):
            raise ValueError("unknown or repeated grouping")
        return self._repo.summarize(principal, flt, group_by)


def record_quietly(service: UsageService | None, call: str, *args: object) -> None:
    """Accounting is optional work: never let it change how a task or a tool call ends."""
    if service is None:
        return
    try:
        getattr(service, call)(*args)
    except (ConflictError, TenantNotFoundError, PermissionDeniedError, ValueError):
        telemetry.count("nexoro.usage.rejected", call=call)
    except Exception:  # noqa: BLE001 - infrastructure trouble is counted, never propagated
        telemetry.count("nexoro.usage.failed", call=call)


__all__ = [
    "Measurement",
    "UsageService",
    "datetime",
    "price_for",
    "record_quietly",
    "task_provenance",
]
