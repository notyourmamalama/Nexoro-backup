"""Tenant-scoped task storage. Every method takes the verified ``TenantPrincipal`` and can only see
that tenant's rows; there is no method that reads across tenants.

``InMemoryRepository`` is for tests. ``app.tasks.postgres`` is the real one (``tsk1_0001``). Both
keep the same rules, and the store, not the caller, is the only clock: it stamps every row, which
is why durations (``lease_seconds``, ``retry_in``) are passed instead of timestamps.

- A state change is a compare-and-set: it answers ``None`` when the row is not in the expected
  state. Two workers can never both win the same task.
- Work is fenced. A worker that claims a task gets its ``attempt`` number; completing, failing or
  moving a step must present that number and its worker name, so a worker that was cancelled, timed
  out or replaced cannot write a result (a duplicate execution is a conflict, not an overwrite).
- Every state change writes its event in the same step (one transaction in PostgreSQL), so the
  history cannot disagree with the state. Events are append-only.
"""

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from uuid import UUID, uuid4

from app.core.security.contracts import TenantPrincipal
from app.skills.errors import ConflictError
from app.tasks.models import (
    TERMINAL,
    Approval,
    ApprovalStatus,
    Event,
    EventType,
    Origin,
    Step,
    StepStatus,
    Task,
    TaskStatus,
)

LEASE_EXPIRED = "lease_expired"
EXECUTION_STOPPED = "execution_stopped"  # all execution stopped by Nexoro staff (ad4_0001)
AGENT_STOPPED = "agent_stopped"  # a deliberate stop of one agent by Nexoro staff (ad3_0001)
TENANT_SUSPENDED = (
    "tenant_suspended"  # a deliberate stop by Nexoro staff (ad2_0001), never a lapsed lease
)
OPEN_APPROVALS = (ApprovalStatus.PENDING, ApprovalStatus.APPROVED, ApprovalStatus.REJECTED)
MAX_ATTEMPTS_CAP = 10  # the database CHECK on tasks.max_attempts


@dataclass(frozen=True)
class NewTask:
    id: UUID
    title: str
    description: str
    input: dict[str, Any]
    priority: int
    status: TaskStatus  # PENDING, or QUEUED when an agent is assigned
    agent_id: UUID | None
    skill_id: UUID | None
    skill_version: int | None
    subject_ref: str | None
    conversation_id: UUID | None
    parent_task_id: UUID | None
    delegated_by_agent_id: UUID | None
    depth: int
    origin: Origin
    max_attempts: int
    tool_scope: list[str]
    idempotency_key: str | None
    request_hash: str | None
    agent_version: int | None = None  # pinned when the task gets its agent


@dataclass(frozen=True)
class NewStep:
    id: UUID
    step_order: int
    title: str
    agent_id: UUID | None
    input: dict[str, Any]


@dataclass(frozen=True)
class NewApproval:
    step_id: UUID | None
    agent_id: UUID
    tool_id: str
    tool_version: int
    connection_id: UUID
    payload: dict[str, Any]
    payload_digest: str
    ttl_seconds: int
    edited_by: UUID | None = None  # the person who wrote this version, when one did


def event_data(**fields: object) -> dict[str, Any]:
    """The small, uniform payload of an event: ids and statuses as text, never a payload copy."""
    return {k: str(v) for k, v in fields.items() if v is not None}


PAUSE_EXPIRED = "pause_expired"  # nobody resumed the paused task in time
WAITED_IN_VAIN = ("the approval did not come", "nobody resumed the paused work")
# the newest of these says who holds a paused task's computer
CONTROL_EVENTS = ("task.paused", "control.taken", "control.returned")


class TaskRepository(Protocol):
    def insert_task(
        self, principal: TenantPrincipal, task: NewTask, steps: Sequence[NewStep]
    ) -> Task: ...

    def get_task(self, principal: TenantPrincipal, task_id: UUID) -> Task | None: ...

    def now(self, principal: TenantPrincipal) -> datetime:
        """The store's clock: the one that stamps every row, so ages compare with it."""
        ...

    def find_by_key(self, principal: TenantPrincipal, key: str) -> Task | None: ...

    def list_tasks(
        self,
        principal: TenantPrincipal,
        *,
        status: TaskStatus | None,
        agent_id: UUID | None,
        parent_task_id: UUID | None,
        limit: int,
        statuses: Sequence[TaskStatus] = (),
        customer_only: bool = False,
        search: str = "",
        before: UUID | None = None,
    ) -> list[Task]: ...

    def list_steps(self, principal: TenantPrincipal, task_id: UUID) -> list[Step]: ...

    def list_events(
        self, principal: TenantPrincipal, task_id: UUID, *, after_seq: int, limit: int
    ) -> list[Event]: ...

    def assign(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        agent_id: UUID,
        agent_version: int | None = None,
    ) -> Task | None:
        """pending, queued or retrying only; a pending task becomes queued. The task is pinned to
        ``agent_version`` together with the agent."""
        ...

    def claim_next(
        self, principal: TenantPrincipal, worker: str, lease_seconds: int
    ) -> Task | None:
        """Atomically take the best runnable task: queued, or retrying and due. Highest priority,
        then oldest. ``attempts`` goes up by one and is the claim's fence."""
        ...

    def tenant_suspended(self, principal: TenantPrincipal) -> bool:
        """True when staff suspended this tenant: claims are refused and renewals fail meanwhile."""
        ...

    def execution_stopped(self, principal: TenantPrincipal) -> bool:
        """True while staff have stopped ALL execution: claims and renewals are refused and a lapsed
        lease settles as ``execution_stopped`` (final), never as a retry."""
        ...

    def agent_stopped(self, principal: TenantPrincipal, agent_id: UUID) -> bool:
        """True when staff stopped this agent (S5-T11): its tasks are not claimed or renewed."""
        ...

    def renew_lease(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        *,
        attempt: int,
        worker: str,
        lease_seconds: int,
    ) -> bool:
        """Push the claim's expiry out to now + ``lease_seconds``, only while ``(attempt, worker)``
        is the live claim: running, same generation, same holder, NOT yet expired. An expired claim
        is never revived (it may already be swept); False means the claim is gone."""
        ...

    def expire_leases(self, principal: TenantPrincipal) -> list[Task]:
        """Running tasks whose claim lapsed: retrying while attempts remain, else failed."""
        ...

    def finish(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        *,
        attempt: int,
        worker: str,
        new: TaskStatus,
        output: dict[str, Any] | None,
        error_code: str | None,
        error_message: str | None,
        retry_in: int | None,
    ) -> Task | None:
        """running -> completed, failed or retrying, only for the claim that holds it."""
        ...

    def cancel_tree(
        self, principal: TenantPrincipal, task_id: UUID, reason: str | None
    ) -> list[Task]:
        """Cancel the task and every non-terminal descendant, their open steps included."""
        ...

    def move_step(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        step_id: UUID,
        *,
        attempt: int,
        worker: str,
        expected: StepStatus,
        new: StepStatus,
        output: dict[str, Any] | None,
        error_code: str | None,
        error_message: str | None,
    ) -> Step | None:
        """Only while the task is running under that claim."""
        ...

    # ------------------------------------------------------------------ approvals (PIB-5)
    # They live here, not in a repository of their own, so a decision, the task's state change and
    # the append-only events happen together (one transaction in PostgreSQL).

    def request_approval(
        self, principal: TenantPrincipal, task_id: UUID, new: NewApproval
    ) -> tuple[Approval, bool] | None:
        """Ask for approval of ONE exact payload. An open request for the same task and payload
        (pending, approved or rejected) is returned instead of a second one: ``(approval, False)``.
        None when the task is missing or finished."""
        ...

    def consume_approval(
        self, principal: TenantPrincipal, task_id: UUID, payload_digest: str
    ) -> Approval | None:
        """Single use: an approved, unexpired approval of exactly this payload becomes consumed,
        once. Anything else (never approved, rejected, expired, revoked, used) is None."""
        ...

    def get_approval(self, principal: TenantPrincipal, approval_id: UUID) -> Approval | None: ...

    def list_approvals(
        self,
        principal: TenantPrincipal,
        *,
        status: ApprovalStatus | None,
        task_id: UUID | None,
        limit: int,
    ) -> list[Approval]: ...

    def decide_approval(
        self, principal: TenantPrincipal, approval_id: UUID, *, approve: bool, reason: str | None
    ) -> Approval | None:
        """pending and unexpired only. Approving re-queues the paused task (a pause is not a failed
        attempt: ``max_attempts`` grows by one, capped); rejecting fails it. The decider can never
        be the requester (a database CHECK as well as the service)."""
        ...

    def revoke_approval(self, principal: TenantPrincipal, approval_id: UUID) -> Approval | None:
        """approved and unused only: withdraws the consent."""
        ...

    def pause_for_approval(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        *,
        attempt: int,
        worker: str,
        approval_id: UUID,
    ) -> str | None:
        """Fenced. running -> awaiting_approval while the approval is pending ("paused"); if it was
        decided meanwhile, no pause: "approved" (go on), "rejected", or "stale" (expired, revoked or
        used). None when the claim was lost."""
        ...

    def pause_for_person(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        *,
        attempt: int,
        worker: str,
        by: UUID,
        seconds: int,
    ) -> bool:
        """Fenced. running -> paused, because ``by`` asked for it. False when the claim was lost."""
        ...

    def controller(self, principal: TenantPrincipal, task_id: UUID) -> UUID | None:
        """Who took the computer of this paused task and has not given it back."""
        ...

    def take_control(self, principal: TenantPrincipal, task_id: UUID) -> bool:
        """The caller holds the paused task's computer. False: it is not paused (any more), or
        somebody else holds it."""
        ...

    def record_control(self, principal: TenantPrincipal, task_id: UUID, **action: object) -> bool:
        """Write down what the caller is about to do there. False: they do not hold it."""
        ...

    def resume_paused(self, principal: TenantPrincipal, task_id: UUID) -> Task | None:
        """paused -> queued, giving the computer back first. None: it is not paused (any more), or
        somebody else holds its computer."""
        ...

    def was_resumed(self, principal: TenantPrincipal, task_id: UUID) -> bool:
        """Whether a person's pause ended right before the current attempt began."""
        ...

    def expire_approvals(self, principal: TenantPrincipal) -> list[Task]:
        """Approvals past their expiry become expired; a task waiting on one fails (returned), and
        so does a paused task that nobody resumed in time."""
        ...


class InMemoryRepository:
    def __init__(self, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._clock = clock
        self._lock = threading.Lock()  # the stand-in for the row locks PostgreSQL takes
        self._tasks: dict[tuple[UUID, UUID], Task] = {}
        self._steps: dict[tuple[UUID, UUID], list[Step]] = {}  # (tenant, task) -> steps in order
        self._events: list[Event] = []
        self._approvals: dict[tuple[UUID, UUID], Approval] = {}
        self.suspended: set[UUID] = (
            set()
        )  # tenants staff have stopped (the stand-in for tenants.status)
        self._halted = False  # all execution stopped (the stand-in for platform_controls)
        self.stopped_at: datetime | None = None
        self.resumed_at: datetime | None = None
        self.stopped_agents: set[UUID] = (
            set()
        )  # agents staff have stopped (stand-in for agents.staff_stopped)

    # ------------------------------------------------------------------ helpers

    def _event(
        self,
        principal: TenantPrincipal,
        task: Task,
        kind: EventType,
        agent_id: UUID | None,
        **data: object,
    ) -> None:
        self._events.append(
            Event(
                seq=len(self._events) + 1,
                tenant_id=task.tenant_id,
                task_id=task.id,
                type=kind,
                agent_id=agent_id,
                actor_id=principal.user_id,
                data=event_data(**data),
                created_at=self._clock(),
            )
        )

    def _put(self, task: Task, **changes: Any) -> Task:
        changed = task.model_copy(update={**changes, "updated_at": self._clock()})
        self._tasks[(task.tenant_id, task.id)] = changed
        return changed

    def _settle_steps(self, task: Task, new: TaskStatus) -> None:
        """Retry resumes where it stopped (completed steps stay); an ended task closes open ones."""
        now = self._clock()
        steps = self._steps.get((task.tenant_id, task.id), [])
        for i, step in enumerate(steps):
            if new is TaskStatus.RETRYING and step.status in (
                StepStatus.RUNNING,
                StepStatus.FAILED,
            ):
                steps[i] = step.model_copy(
                    update={
                        "status": StepStatus.PENDING,
                        "started_at": None,
                        "completed_at": None,
                        "error_code": None,
                        "error_message": None,
                    }
                )
            elif new in (TaskStatus.FAILED, TaskStatus.CANCELLED) and step.status in (
                StepStatus.PENDING,
                StepStatus.RUNNING,
            ):
                steps[i] = step.model_copy(
                    update={"status": StepStatus.CANCELLED, "completed_at": now}
                )

    def _fenced(self, task: Task | None, attempt: int, worker: str) -> Task | None:
        if (
            task is not None
            and task.status is TaskStatus.RUNNING
            and task.attempts == attempt
            and task.claimed_by == worker
        ):
            return task
        return None

    # ------------------------------------------------------------------ writes

    def insert_task(
        self, principal: TenantPrincipal, task: NewTask, steps: Sequence[NewStep]
    ) -> Task:
        tenant, now = principal.tenant.tenant_id, self._clock()
        with self._lock:
            if task.idempotency_key is not None and any(
                t.tenant_id == tenant and t.idempotency_key == task.idempotency_key
                for t in self._tasks.values()
            ):
                raise ConflictError  # the unique index in PostgreSQL
            stored = Task(
                id=task.id,
                tenant_id=tenant,
                title=task.title,
                description=task.description,
                input=task.input,
                output=None,
                status=task.status,
                priority=task.priority,
                agent_id=task.agent_id,
                agent_version=task.agent_version,
                skill_id=task.skill_id,
                skill_version=task.skill_version,
                subject_ref=task.subject_ref,
                conversation_id=task.conversation_id,
                parent_task_id=task.parent_task_id,
                delegated_by_agent_id=task.delegated_by_agent_id,
                depth=task.depth,
                origin=task.origin,
                attempts=0,
                max_attempts=task.max_attempts,
                tool_scope=list(task.tool_scope),
                available_at=None,
                claimed_by=None,
                claim_expires_at=None,
                error_code=None,
                error_message=None,
                idempotency_key=task.idempotency_key,
                request_hash=task.request_hash,
                created_by=principal.user_id,
                created_at=now,
                updated_at=now,
                started_at=None,
                completed_at=None,
            )
            self._tasks[(tenant, task.id)] = stored
            self._steps[(tenant, task.id)] = [
                Step(
                    id=s.id,
                    tenant_id=tenant,
                    task_id=task.id,
                    step_order=s.step_order,
                    title=s.title,
                    agent_id=s.agent_id,
                    input=s.input,
                    output=None,
                    status=StepStatus.PENDING,
                    error_code=None,
                    error_message=None,
                    created_at=now,
                    started_at=None,
                    completed_at=None,
                )
                for s in steps
            ]
            self._event(
                principal, stored, EventType.CREATED, stored.agent_id, origin=task.origin.value
            )
            if task.agent_id is not None:
                self._event(principal, stored, EventType.ASSIGNED, stored.agent_id)
                self._event(principal, stored, EventType.QUEUED, stored.agent_id)
            parent = self._tasks.get((tenant, task.parent_task_id)) if task.parent_task_id else None
            if parent is not None:
                self._event(
                    principal,
                    parent,
                    EventType.DELEGATED,
                    task.delegated_by_agent_id,
                    child_task_id=task.id,
                    to_agent_id=task.agent_id,
                )
            return stored

    def assign(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        agent_id: UUID,
        agent_version: int | None = None,
    ) -> Task | None:
        with self._lock:
            task = self._tasks.get((principal.tenant.tenant_id, task_id))
            if task is None or task.status not in (
                TaskStatus.PENDING,
                TaskStatus.QUEUED,
                TaskStatus.RETRYING,
            ):
                return None
            was_pending = task.status is TaskStatus.PENDING
            changed = self._put(
                task,
                agent_id=agent_id,
                agent_version=agent_version,
                status=TaskStatus.QUEUED if was_pending else task.status,
            )
            self._event(
                principal, changed, EventType.ASSIGNED, agent_id, previous_agent_id=task.agent_id
            )
            if was_pending:
                self._event(principal, changed, EventType.QUEUED, agent_id)
            return changed

    def claim_next(
        self, principal: TenantPrincipal, worker: str, lease_seconds: int
    ) -> Task | None:
        tenant, now = principal.tenant.tenant_id, self._clock()
        if tenant in self.suspended or self.halted:
            return None
        with self._lock:
            due = [
                t
                for (tn, _), t in self._tasks.items()
                if tn == tenant
                and t.agent_id is not None
                and t.agent_id not in self.stopped_agents
                and (
                    t.status is TaskStatus.QUEUED
                    or (
                        t.status is TaskStatus.RETRYING
                        and t.available_at is not None
                        and t.available_at <= now
                    )
                )
            ]
            if not due:
                return None
            best = min(due, key=lambda t: (-t.priority, t.created_at, str(t.id)))
            claimed = self._put(
                best,
                status=TaskStatus.RUNNING,
                attempts=best.attempts + 1,
                claimed_by=worker,
                claim_expires_at=now + timedelta(seconds=lease_seconds),
                started_at=best.started_at or now,
                available_at=None,
            )
            self._event(
                principal, claimed, EventType.STARTED, claimed.agent_id, attempt=claimed.attempts
            )
            return claimed

    def renew_lease(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        *,
        attempt: int,
        worker: str,
        lease_seconds: int,
    ) -> bool:
        now = self._clock()
        if principal.tenant.tenant_id in self.suspended or self.halted:
            return False
        with self._lock:
            task = self._fenced(
                self._tasks.get((principal.tenant.tenant_id, task_id)), attempt, worker
            )
            if task is None or task.claim_expires_at is None or task.claim_expires_at <= now:
                return False
            if task.agent_id in self.stopped_agents:
                return False
            self._put(task, claim_expires_at=now + timedelta(seconds=lease_seconds))
            return True

    def tenant_suspended(self, principal: TenantPrincipal) -> bool:
        return principal.tenant.tenant_id in self.suspended

    @property
    def halted(self) -> bool:
        return self._halted

    @halted.setter
    def halted(self, value: bool) -> None:
        """Stop or resume everything, remembering when (``stopped_at`` / ``resumed_at``)."""
        if value and not self._halted:
            self.stopped_at = self._clock()
        if self._halted and not value:
            self.resumed_at = self._clock()
        self._halted = value

    def lease_stopped(self, expires: datetime) -> bool:
        """The lease ran out DURING a stop: after it began, while it lasts or by the resume."""
        return (
            self.stopped_at is not None
            and self.stopped_at <= expires
            and (self._halted or (self.resumed_at is not None and expires <= self.resumed_at))
        )

    def execution_stopped(self, principal: TenantPrincipal) -> bool:
        return self.halted

    def agent_stopped(self, principal: TenantPrincipal, agent_id: UUID) -> bool:
        return agent_id in self.stopped_agents

    def stop_agent(self, tenant: UUID, agent: UUID) -> None:
        """Stand-in for ``nexoro_admin.set_agent_stop``: the agent is stopped and ITS running tasks
        end FAILED as ``agent_stopped``, steps closed (one transaction in PostgreSQL)."""
        with self._lock:
            self.stopped_agents.add(agent)
            for (tn, _), task in list(self._tasks.items()):
                if tn == tenant and task.agent_id == agent and task.status is TaskStatus.RUNNING:
                    changed = self._put(
                        task, status=TaskStatus.FAILED, error_code=AGENT_STOPPED,
                        error_message="stopped: this agent was stopped by Nexoro staff",
                        completed_at=self._clock(), claimed_by=None, claim_expires_at=None,
                    )  # fmt: skip
                    self._settle_steps(changed, TaskStatus.FAILED)

    def suspend(self, tenant: UUID) -> None:
        """Stand-in for ``nexoro_admin.set_tenant_status``: the tenant is stopped and its running
        tasks end FAILED as ``tenant_suspended``, steps closed (one transaction in PostgreSQL)."""
        with self._lock:
            self.suspended.add(tenant)
            for (tn, _), task in list(self._tasks.items()):
                if tn == tenant and task.status is TaskStatus.RUNNING:
                    now = self._clock()
                    changed = self._put(
                        task, status=TaskStatus.FAILED, error_code=TENANT_SUSPENDED,
                        error_message="stopped: this workspace was suspended by Nexoro staff",
                        completed_at=now, claimed_by=None, claim_expires_at=None,
                    )  # fmt: skip
                    self._settle_steps(changed, TaskStatus.FAILED)

    def expire_leases(self, principal: TenantPrincipal) -> list[Task]:
        tenant, now = principal.tenant.tenant_id, self._clock()
        out: list[Task] = []
        with self._lock:
            for (tn, _), task in list(self._tasks.items()):
                if (
                    tn != tenant
                    or task.status is not TaskStatus.RUNNING
                    or task.claim_expires_at is None
                    or task.claim_expires_at >= now
                ):
                    continue
                during_stop = self.lease_stopped(task.claim_expires_at)
                retry = task.attempts < task.max_attempts and not during_stop
                new = TaskStatus.RETRYING if retry else TaskStatus.FAILED
                code = EXECUTION_STOPPED if during_stop else LEASE_EXPIRED
                changed = self._put(
                    task,
                    status=new,
                    available_at=now if retry else None,
                    completed_at=None if retry else now,
                    error_code=code,
                    error_message="all execution was stopped by Nexoro staff"
                    if during_stop
                    else "the worker stopped responding",
                    claimed_by=None,
                    claim_expires_at=None,
                )
                self._settle_steps(changed, new)
                kind = EventType.RETRYING if retry else EventType.FAILED
                self._event(principal, changed, kind, changed.agent_id, error_code=code)
                out.append(changed)
        return out

    def finish(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        *,
        attempt: int,
        worker: str,
        new: TaskStatus,
        output: dict[str, Any] | None,
        error_code: str | None,
        error_message: str | None,
        retry_in: int | None,
    ) -> Task | None:
        now = self._clock()
        with self._lock:
            task = self._fenced(
                self._tasks.get((principal.tenant.tenant_id, task_id)), attempt, worker
            )
            if task is None:
                return None
            retrying = new is TaskStatus.RETRYING
            changed = self._put(
                task,
                status=new,
                output=output,
                error_code=error_code,
                error_message=error_message,
                available_at=now + timedelta(seconds=retry_in or 0) if retrying else None,
                completed_at=None if retrying else now,
                claimed_by=None,
                claim_expires_at=None,
            )
            self._settle_steps(changed, new)
            kind = {
                TaskStatus.COMPLETED: EventType.COMPLETED,
                TaskStatus.FAILED: EventType.FAILED,
                TaskStatus.RETRYING: EventType.RETRYING,
            }[new]
            self._event(
                principal, changed, kind, changed.agent_id, attempt=attempt, error_code=error_code
            )
            return changed

    def cancel_tree(
        self, principal: TenantPrincipal, task_id: UUID, reason: str | None
    ) -> list[Task]:
        tenant, now = principal.tenant.tenant_id, self._clock()
        out: list[Task] = []
        with self._lock:
            pending = [task_id]
            while pending:
                current = self._tasks.get((tenant, pending.pop(0)))
                if current is None:
                    continue
                pending += [
                    t.id
                    for (tn, _), t in self._tasks.items()
                    if tn == tenant and t.parent_task_id == current.id
                ]
                if current.status in TERMINAL:
                    continue
                changed = self._put(
                    current,
                    status=TaskStatus.CANCELLED,
                    completed_at=now,
                    claimed_by=None,
                    claim_expires_at=None,
                )
                self._settle_steps(changed, TaskStatus.CANCELLED)
                self._event(
                    principal, changed, EventType.CANCELLED, changed.agent_id, reason=reason
                )
                self._revoke_open(principal, changed)
                out.append(changed)
        return out

    def move_step(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        step_id: UUID,
        *,
        attempt: int,
        worker: str,
        expected: StepStatus,
        new: StepStatus,
        output: dict[str, Any] | None,
        error_code: str | None,
        error_message: str | None,
    ) -> Step | None:
        tenant, now = principal.tenant.tenant_id, self._clock()
        with self._lock:
            task = self._fenced(self._tasks.get((tenant, task_id)), attempt, worker)
            steps = self._steps.get((tenant, task_id), [])
            index = next((i for i, s in enumerate(steps) if s.id == step_id), None)
            if task is None or index is None or steps[index].status is not expected:
                return None
            step = steps[index]
            changed = step.model_copy(
                update={
                    "status": new,
                    "output": output,
                    "error_code": error_code,
                    "error_message": error_message,
                    "started_at": now if new is StepStatus.RUNNING else step.started_at,
                    "completed_at": None if new is StepStatus.RUNNING else now,
                }
            )
            steps[index] = changed
            kind = {
                StepStatus.RUNNING: EventType.STEP_STARTED,
                StepStatus.COMPLETED: EventType.STEP_COMPLETED,
                StepStatus.FAILED: EventType.STEP_FAILED,
            }[new]
            self._event(
                principal,
                task,
                kind,
                step.agent_id,
                step_id=step_id,
                step_order=step.step_order,
                error_code=error_code,
            )
            return changed

    # ------------------------------------------------------------------ approvals

    def _put_approval(self, approval: Approval, **changes: Any) -> Approval:
        changed = approval.model_copy(update=changes)
        self._approvals[(approval.tenant_id, approval.id)] = changed
        return changed

    def _approval_event(
        self,
        principal: TenantPrincipal,
        approval: Approval,
        kind: EventType,
        edited_by: UUID | None = None,
    ) -> None:
        task = self._tasks[(approval.tenant_id, approval.task_id)]
        self._event(
            principal,
            task,
            kind,
            approval.agent_id,
            approval_id=approval.id,
            tool_id=approval.tool_id,
            payload_digest=approval.payload_digest,
            edited_by=edited_by,
        )

    def _revoke_open(self, principal: TenantPrincipal, task: Task) -> None:
        for approval in list(self._approvals.values()):
            if approval.task_id == task.id and approval.status in (
                ApprovalStatus.PENDING,
                ApprovalStatus.APPROVED,
            ):
                revoked = self._put_approval(approval, status=ApprovalStatus.REVOKED)
                self._approval_event(principal, revoked, EventType.APPROVAL_REVOKED)

    def _expire_locked(self, principal: TenantPrincipal) -> list[Task]:
        tenant, now, failed = principal.tenant.tenant_id, self._clock(), []
        for approval in list(self._approvals.values()):
            if (
                approval.tenant_id != tenant
                or approval.status not in (ApprovalStatus.PENDING, ApprovalStatus.APPROVED)
                or approval.expires_at > now
            ):
                continue
            was_pending = approval.status is ApprovalStatus.PENDING
            expired = self._put_approval(approval, status=ApprovalStatus.EXPIRED)
            self._approval_event(principal, expired, EventType.APPROVAL_EXPIRED)
            task = self._tasks.get((tenant, approval.task_id))
            if was_pending and task is not None and task.status is TaskStatus.AWAITING_APPROVAL:
                failed.append(self._fail_waiting(principal, task, "approval_expired"))
        for (owner, _), task in list(self._tasks.items()):
            if owner == tenant and task.status is TaskStatus.PAUSED and not self._in_time(task):
                failed.append(self._fail_waiting(principal, task, PAUSE_EXPIRED))
        return failed

    def _fail_waiting(self, principal: TenantPrincipal, task: Task, code: str) -> Task:
        failed = self._put(
            task,
            status=TaskStatus.FAILED,
            error_code=code,
            error_message=WAITED_IN_VAIN[code == PAUSE_EXPIRED],
            available_at=None,
            completed_at=self._clock(),
        )
        self._settle_steps(failed, TaskStatus.FAILED)
        self._event(principal, failed, EventType.FAILED, failed.agent_id, error_code=code)
        return failed

    def request_approval(
        self, principal: TenantPrincipal, task_id: UUID, new: NewApproval
    ) -> tuple[Approval, bool] | None:
        tenant, now = principal.tenant.tenant_id, self._clock()
        with self._lock:
            self._expire_locked(principal)
            task = self._tasks.get((tenant, task_id))
            if task is None or task.status in TERMINAL:
                return None
            for existing in self._approvals.values():
                if (
                    existing.tenant_id == tenant
                    and existing.task_id == task_id
                    and existing.payload_digest == new.payload_digest
                    and existing.status in OPEN_APPROVALS
                ):
                    return existing, False
            approval = Approval(
                id=uuid4(),
                tenant_id=tenant,
                task_id=task_id,
                step_id=new.step_id,
                agent_id=new.agent_id,
                tool_id=new.tool_id,
                tool_version=new.tool_version,
                connection_id=new.connection_id,
                payload=new.payload,
                payload_digest=new.payload_digest,
                status=ApprovalStatus.PENDING,
                requested_by=principal.user_id,
                decided_by=None,
                decided_at=None,
                decision_reason=None,
                consumed_at=None,
                expires_at=now + timedelta(seconds=new.ttl_seconds),
                created_at=now,
            )
            self._approvals[(tenant, approval.id)] = approval
            self._approval_event(principal, approval, EventType.APPROVAL_REQUESTED, new.edited_by)
            return approval, True

    def consume_approval(
        self, principal: TenantPrincipal, task_id: UUID, payload_digest: str
    ) -> Approval | None:
        tenant = principal.tenant.tenant_id
        with self._lock:
            self._expire_locked(principal)
            for approval in self._approvals.values():
                if (
                    approval.tenant_id == tenant
                    and approval.task_id == task_id
                    and approval.payload_digest == payload_digest
                    and approval.status is ApprovalStatus.APPROVED
                ):
                    used = self._put_approval(
                        approval, status=ApprovalStatus.CONSUMED, consumed_at=self._clock()
                    )
                    self._approval_event(principal, used, EventType.APPROVAL_CONSUMED)
                    return used
        return None

    def get_approval(self, principal: TenantPrincipal, approval_id: UUID) -> Approval | None:
        return self._approvals.get((principal.tenant.tenant_id, approval_id))

    def list_approvals(
        self,
        principal: TenantPrincipal,
        *,
        status: ApprovalStatus | None,
        task_id: UUID | None,
        limit: int,
    ) -> list[Approval]:
        tenant = principal.tenant.tenant_id
        rows = [
            a
            for a in self._approvals.values()
            if a.tenant_id == tenant
            and (status is None or a.status is status)
            and (task_id is None or a.task_id == task_id)
        ]
        rows.sort(key=lambda a: (a.created_at, str(a.id)), reverse=True)
        return rows[:limit]

    def decide_approval(
        self, principal: TenantPrincipal, approval_id: UUID, *, approve: bool, reason: str | None
    ) -> Approval | None:
        tenant, now = principal.tenant.tenant_id, self._clock()
        with self._lock:
            self._expire_locked(principal)
            approval = self._approvals.get((tenant, approval_id))
            if approval is None or approval.status is not ApprovalStatus.PENDING:
                return None
            if approval.requested_by == principal.user_id:
                raise ConflictError  # the database CHECK: nobody decides their own request
            decided = self._put_approval(
                approval,
                status=ApprovalStatus.APPROVED if approve else ApprovalStatus.REJECTED,
                decided_by=principal.user_id,
                decided_at=now,
                decision_reason=reason,
            )
            self._approval_event(
                principal,
                decided,
                EventType.APPROVAL_APPROVED if approve else EventType.APPROVAL_REJECTED,
            )
            task = self._tasks.get((tenant, approval.task_id))
            if task is not None and task.status is TaskStatus.AWAITING_APPROVAL:
                if not approve:
                    self._fail_waiting(principal, task, "approval_rejected")
                else:
                    new_max = min(task.max_attempts + 1, MAX_ATTEMPTS_CAP)
                    if task.attempts >= new_max:
                        self._fail_waiting(principal, task, "attempts_exhausted")
                    else:
                        queued = self._put(task, status=TaskStatus.QUEUED, max_attempts=new_max)
                        self._event(principal, queued, EventType.QUEUED, queued.agent_id)
            return decided

    def revoke_approval(self, principal: TenantPrincipal, approval_id: UUID) -> Approval | None:
        tenant = principal.tenant.tenant_id
        with self._lock:
            self._expire_locked(principal)
            approval = self._approvals.get((tenant, approval_id))
            if approval is None or approval.status is not ApprovalStatus.APPROVED:
                return None
            revoked = self._put_approval(approval, status=ApprovalStatus.REVOKED)
            self._approval_event(principal, revoked, EventType.APPROVAL_REVOKED)
            return revoked

    def pause_for_approval(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        *,
        attempt: int,
        worker: str,
        approval_id: UUID,
    ) -> str | None:
        tenant = principal.tenant.tenant_id
        with self._lock:
            self._expire_locked(principal)
            task = self._fenced(self._tasks.get((tenant, task_id)), attempt, worker)
            approval = self._approvals.get((tenant, approval_id))
            if task is None or approval is None or approval.task_id != task_id:
                return None
            if approval.status is not ApprovalStatus.PENDING:
                return {
                    ApprovalStatus.APPROVED: "approved",
                    ApprovalStatus.REJECTED: "rejected",
                }.get(approval.status, "stale")
            paused = self._put(
                task, status=TaskStatus.AWAITING_APPROVAL, claimed_by=None, claim_expires_at=None
            )
            self._unstart_steps(paused)  # the protected action has not run
            self._event(
                principal,
                paused,
                EventType.AWAITING_APPROVAL,
                paused.agent_id,
                approval_id=approval_id,
            )
            return "paused"

    def _unstart_steps(self, task: Task) -> None:
        steps = self._steps.get((task.tenant_id, task.id), [])
        for i, step in enumerate(steps):
            if step.status is StepStatus.RUNNING:
                steps[i] = step.model_copy(
                    update={"status": StepStatus.PENDING, "started_at": None}
                )

    # ------------------------------------------------------------------ a person at the computer

    def _in_time(self, task: Task) -> bool:
        return task.available_at is not None and task.available_at > self._clock()

    def _paused(self, principal: TenantPrincipal, task_id: UUID) -> Task | None:
        task = self._tasks.get((principal.tenant.tenant_id, task_id))
        found = task is not None and task.status is TaskStatus.PAUSED and self._in_time(task)
        return task if found else None

    def pause_for_person(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        *,
        attempt: int,
        worker: str,
        by: UUID,
        seconds: int,
    ) -> bool:
        with self._lock:
            task = self._fenced(
                self._tasks.get((principal.tenant.tenant_id, task_id)), attempt, worker
            )
            if task is None:
                return False
            until = self._clock() + timedelta(seconds=seconds)
            paused = self._put(
                task, status=TaskStatus.PAUSED, claimed_by=None, claim_expires_at=None,
                available_at=until,
            )  # fmt: skip
            self._unstart_steps(paused)
            self._event(principal, paused, EventType.PAUSED, paused.agent_id, requested_by=by)
            return True

    def controller(self, principal: TenantPrincipal, task_id: UUID) -> UUID | None:
        for event in reversed(self._events):
            if (event.tenant_id, event.task_id) == (principal.tenant.tenant_id, task_id) and (
                event.type.value in CONTROL_EVENTS
            ):
                return event.actor_id if event.type is EventType.CONTROL_TAKEN else None
        return None

    def take_control(self, principal: TenantPrincipal, task_id: UUID) -> bool:
        with self._lock:
            task, holder = self._paused(principal, task_id), self.controller(principal, task_id)
            if task is None or holder not in (None, principal.user_id):
                return False
            if holder is None:
                self._event(principal, task, EventType.CONTROL_TAKEN, task.agent_id)
            return True

    def record_control(self, principal: TenantPrincipal, task_id: UUID, **action: object) -> bool:
        with self._lock:
            task = self._paused(principal, task_id)
            if task is None or self.controller(principal, task_id) != principal.user_id:
                return False
            self._event(principal, task, EventType.CONTROL_ACTION, task.agent_id, **action)
            return True

    def resume_paused(self, principal: TenantPrincipal, task_id: UUID) -> Task | None:
        with self._lock:
            task, holder = self._paused(principal, task_id), self.controller(principal, task_id)
            if task is None or holder not in (None, principal.user_id):
                return None
            if holder is not None:
                self._event(principal, task, EventType.CONTROL_RETURNED, task.agent_id)
            queued = self._put(
                task,
                status=TaskStatus.QUEUED,
                available_at=None,
                max_attempts=min(task.max_attempts + 1, MAX_ATTEMPTS_CAP),
            )
            self._event(principal, queued, EventType.RESUMED, queued.agent_id)
            return queued

    def was_resumed(self, principal: TenantPrincipal, task_id: UUID) -> bool:
        kinds = [
            e.type
            for e in self._events
            if (e.tenant_id, e.task_id) == (principal.tenant.tenant_id, task_id)
            and e.type in (EventType.STARTED, EventType.RESUMED)
        ]
        return kinds[-2:] == [EventType.RESUMED, EventType.STARTED]

    def expire_approvals(self, principal: TenantPrincipal) -> list[Task]:
        with self._lock:
            return self._expire_locked(principal)

    # ------------------------------------------------------------------ reads

    def get_task(self, principal: TenantPrincipal, task_id: UUID) -> Task | None:
        return self._tasks.get((principal.tenant.tenant_id, task_id))

    def now(self, principal: TenantPrincipal) -> datetime:
        return self._clock()

    def find_by_key(self, principal: TenantPrincipal, key: str) -> Task | None:
        tenant = principal.tenant.tenant_id
        return next(
            (t for t in self._tasks.values() if t.tenant_id == tenant and t.idempotency_key == key),
            None,
        )

    def list_tasks(
        self,
        principal: TenantPrincipal,
        *,
        status: TaskStatus | None,
        agent_id: UUID | None,
        parent_task_id: UUID | None,
        limit: int,
        statuses: Sequence[TaskStatus] = (),
        customer_only: bool = False,
        search: str = "",
        before: UUID | None = None,
    ) -> list[Task]:
        tenant = principal.tenant.tenant_id
        rows = [
            t
            for t in self._tasks.values()
            if t.tenant_id == tenant
            and (status is None or t.status is status)
            and (agent_id is None or t.agent_id == agent_id)
            and (parent_task_id is None or t.parent_task_id == parent_task_id)
        ]

        def order(t: Task) -> tuple[datetime, str]:
            return t.created_at, str(t.id)

        if statuses:
            rows = [t for t in rows if t.status in statuses]
        if customer_only:
            internal = ("reply:", "synth:", "delegate:", "escalate:")
            rows = [
                t
                for t in rows
                if t.parent_task_id is None
                and t.origin is not Origin.DELEGATION
                and not (t.idempotency_key or "").startswith(internal)
            ]
        if search:

            def said(t: Task) -> str:
                # a chat request's words are the prompt of its first step (its title is shortened)
                chat = (t.idempotency_key or "").startswith("turn:")
                steps = self._steps.get((tenant, t.id), []) if chat else []
                prompts = [str((s.input.get("model") or {}).get("prompt") or "") for s in steps]
                return "\n".join([t.title, t.description, *prompts]).lower()

            rows = [t for t in rows if search.lower() in said(t)]
        if before is not None:
            mark = self._tasks.get((tenant, before))
            if mark is None:
                return []
            rows = [t for t in rows if order(t) < order(mark)]
        rows.sort(key=order, reverse=True)
        return rows[:limit]

    def list_steps(self, principal: TenantPrincipal, task_id: UUID) -> list[Step]:
        return list(self._steps.get((principal.tenant.tenant_id, task_id), []))

    def list_events(
        self, principal: TenantPrincipal, task_id: UUID, *, after_seq: int, limit: int
    ) -> list[Event]:
        tenant = principal.tenant.tenant_id
        rows = [
            e
            for e in self._events
            if e.tenant_id == tenant and e.task_id == task_id and e.seq > after_seq
        ]
        return rows[:limit]
