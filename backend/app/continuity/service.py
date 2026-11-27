"""Continuity operations for an authorized tenant principal.

``HandoverService`` keeps the append-only working record of a task. ``AgentStateService`` lets an
agent's decisions and learnings persist ACROSS tasks by writing them to the existing memory system,
always as unverified agent inferences with a reference back to the task, agent and version they came
from; a person promotes them through the normal memory verification path. Nothing here creates
verified knowledge, a second store or a model-specific record."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from app.agents.service import MANAGE_ROLES
from app.connectors.repository import ConnectorRepository
from app.continuity.models import Handover, HandoverState, ProposalSpec, StepRef
from app.continuity.repository import HandoverRepository, NewHandover
from app.continuity.safety import redact, reject_secrets
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError, TenantPrincipal
from app.memory.models import Memory, MemoryCategory, MemoryCreate, SourceKind, SubjectRef
from app.memory.repository import ClaimFence, MemoryRepository, StaleClaimError
from app.memory.service import MemoryService
from app.skills.errors import ConflictError
from app.tasks.models import ACTIVE, Step, StepStatus, Task, TaskStatus
from app.tasks.repository import TaskRepository


def derive_state(task: Task, steps: list[Step], error_code: str | None = None) -> HandoverState:
    """The checkpoint that can be computed from the authoritative records alone: what is done, what
    is left, where to resume and how the last attempt ended. No decision or finding is invented."""
    done = [s for s in steps if s.status is StepStatus.COMPLETED]
    todo = sorted(
        (s for s in steps if s.status is not StepStatus.COMPLETED), key=lambda s: s.step_order
    )
    return HandoverState(
        objective=redact(task.title),
        completed=[StepRef(step_id=s.id, title=redact(s.title)) for s in done][:50],
        remaining=[redact(s.title) for s in todo][:50],
        next_action=f"Resume at step {todo[0].step_order}: {redact(todo[0].title)}"[:500]
        if todo
        else None,
        uncertainties=[f"The last attempt ended with {error_code}"] if error_code else [],
    )


class HandoverService:
    def __init__(self, handovers: HandoverRepository, tasks: TaskRepository) -> None:
        self._handovers = handovers
        self._tasks = tasks

    @staticmethod
    def _require_manage(principal: TenantPrincipal) -> None:
        if principal.tenant.role not in MANAGE_ROLES:
            raise PermissionDeniedError

    def _task(self, principal: TenantPrincipal, task_id: UUID) -> Task:
        task = self._tasks.get_task(principal, task_id)
        if task is None:
            raise TenantNotFoundError
        return task

    def _store(
        self, principal: TenantPrincipal, task: Task, state: HandoverState, source: str
    ) -> Handover:
        newest = self._handovers.latest(principal, task.id)
        if (
            newest is not None
            and newest.state == state
            and newest.source == source
            and newest.agent_version == task.agent_version
        ):
            return newest  # a repeat records nothing new
        return self._handovers.insert(
            principal,
            NewHandover(
                task_id=task.id, attempt=task.attempts, agent_id=task.agent_id,
                agent_version=task.agent_version, source=source, state=state,  # type: ignore[arg-type]
            ),
        )  # fmt: skip

    def record(self, principal: TenantPrincipal, task_id: UUID, state: HandoverState) -> Handover:
        """A checkpoint written by a person or the agent, while the task is not over."""
        self._require_manage(principal)
        task = self._task(principal, task_id)
        if task.status not in ACTIVE:
            raise ConflictError
        return self._store(principal, task, state, "recorded")

    def checkpoint(
        self, principal: TenantPrincipal, task_id: UUID, error_code: str | None = None
    ) -> Handover:
        """A checkpoint derived from the task's own records (used when an attempt ends)."""
        self._require_manage(principal)
        task = self._task(principal, task_id)
        state = derive_state(task, self._tasks.list_steps(principal, task_id), error_code)
        return self._store(principal, task, state, "derived")

    def latest(self, principal: TenantPrincipal, task_id: UUID) -> Handover:
        self._require_manage(principal)
        self._task(principal, task_id)
        found = self._handovers.latest(principal, task_id)
        if found is None:
            raise TenantNotFoundError
        return found

    def history(self, principal: TenantPrincipal, task_id: UUID, limit: int = 20) -> list[Handover]:
        self._require_manage(principal)
        self._task(principal, task_id)
        return self._handovers.list(principal, task_id, limit)


class ProposalRejectedError(Exception):
    """A proposal that cannot be stored as asked. ``code`` is a fixed, non-sensitive reason."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Proposed:
    memory: Memory
    created: bool  # False: the same proposal was already recorded (a retry)


class AgentStateService:
    """Persistent decisions and learnings, written through ``MemoryService``.

    ``record_decision`` and ``record_learning`` store AGENT INFERENCES and are reserved for a
    trusted execution adapter that runs an actual agent; no such adapter exists, so nothing in the
    runner or the API calls them. What a task's own input carries goes through
    ``propose_caller_supplied``, which never claims agent authorship."""

    def __init__(
        self,
        memory: MemoryService,
        tasks: TaskRepository,
        memories: MemoryRepository | None = None,
        connectors: ConnectorRepository | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._memory = memory
        self._tasks = tasks
        self._memories = memories
        self._connectors = connectors
        self._clock = clock

    # ------------------------------------------------------------------ the execution path

    def propose_caller_supplied(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        *,
        attempt: int,
        worker: str,
        spec: ProposalSpec,
    ) -> Proposed:
        """Record a decision or learning that CAME WITH the task (its step input), as an unverified
        claim with caller-supplied provenance. It is not an agent inference: nothing in the system
        executes an agent that could have produced it, so it is stored as a conversation-sourced
        claim whose source reference starts with ``caller:``. Only the worker holding the task's
        current claim may store it, the claim is re-checked atomically with the write, every
        evidence reference must be a persisted record of this task, and a repeat (a retry) is
        recognised rather than stored twice."""
        task = self._tasks.get_task(principal, task_id)
        if task is None:
            raise TenantNotFoundError
        fence = ClaimFence(task_id=task.id, worker=worker, attempt=attempt)
        expires = task.claim_expires_at
        if (
            task.status is not TaskStatus.RUNNING
            or task.claimed_by != worker
            or task.attempts != attempt
            or expires is None
            or expires <= self._clock()
        ):
            raise StaleClaimError  # an early, cheap refusal; the insert below is the authority
        evidence = self._evidence(principal, task, spec.evidence)
        label = "Decision" if spec.kind == "decision" else "Learning"
        text = (
            f"{label} (caller-supplied): {spec.content}"
            + (f" | Rationale: {spec.rationale}" if spec.rationale else "")
            + " | Evidence: "
            + ", ".join(evidence)
        )
        try:
            stored = self._store(
                principal, task_id, prefix=spec.kind, key=spec.key, text=text,
                subject_ref=spec.subject_ref, caller_supplied=True, fence=fence,
            )  # fmt: skip
        except ValueError:
            raise ProposalRejectedError("secret_detected") from None
        except StaleClaimError:
            raise
        except ConflictError:
            found = self._existing(principal, task, spec, text)
            if found is None:
                raise
            return Proposed(found, False)
        return Proposed(stored, True)

    def _existing(
        self, principal: TenantPrincipal, task: Task, spec: ProposalSpec, text: str
    ) -> Memory | None:
        if self._memories is None:
            return None
        category = MemoryCategory.CUSTOMER if spec.subject_ref else MemoryCategory.BUSINESS
        for memory in self._memories.active_by_key(
            principal, category, spec.subject_ref, f"{spec.kind}.{spec.key}"
        ):
            if memory.content.strip() == text[:4000].strip():
                return memory
        return None

    def _evidence(self, principal: TenantPrincipal, task: Task, refs: list[str]) -> list[str]:
        """Each reference must resolve, in THIS tenant, to a persisted record of THIS task: a
        completed step, a tool execution recorded for it, the task itself, or one of its own
        completed child tasks. Anything else (missing, invented, another task's or tenant's) is
        refused. Returns the canonical references."""
        steps = self._tasks.list_steps(principal, task.id)
        checked: list[str] = []
        for ref in refs:
            kind, _, rest = ref.partition(":")
            canonical: str | None = None
            if kind == "step":
                step = self._step(steps, rest)
                if step is not None and step.status is StepStatus.COMPLETED:
                    canonical = f"step:{step.id}"
            elif kind == "execution":
                found = self._execution(principal, task, rest)
                canonical = f"execution:{found}" if found else None
            elif kind == "task":
                canonical = self._task_ref(principal, task, rest)
            if canonical is None:
                raise ProposalRejectedError("invalid_evidence")
            if canonical not in checked:
                checked.append(canonical)
        return checked

    @staticmethod
    def _step(steps: list[Step], rest: str) -> Step | None:
        if rest.startswith("#"):
            return next((s for s in steps if str(s.step_order) == rest[1:]), None)
        number = _uuid(rest)
        return next((s for s in steps if s.id == number), None) if number else None

    def _execution(self, principal: TenantPrincipal, task: Task, rest: str) -> UUID | None:
        number = _uuid(rest)
        if number is None or self._connectors is None:
            return None
        runs = self._connectors.list_executions(
            principal, tool_id=None, agent_id=None, task_id=task.id, connection_id=None, limit=200
        )
        return number if any(r.id == number for r in runs) else None

    def _task_ref(self, principal: TenantPrincipal, task: Task, rest: str) -> str | None:
        number = _uuid(rest)
        if number is None:
            return None
        if number == task.id:
            return f"task:{number}"
        child = self._tasks.get_task(principal, number)
        if (
            child is not None
            and child.parent_task_id == task.id
            and child.status is TaskStatus.COMPLETED
        ):
            return f"task:{number}"
        return None

    def _store(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        *,
        prefix: str,
        key: str,
        text: str,
        subject_ref: SubjectRef | None,
        caller_supplied: bool = False,
        fence: ClaimFence | None = None,
    ) -> Memory:
        task = self._tasks.get_task(principal, task_id)
        if task is None:
            raise TenantNotFoundError
        if task.agent_id is None or task.agent_version is None:
            raise ConflictError  # only a task with its pinned agent can leave something behind
        reject_secrets(text)
        origin = f"task:{task.id}@agent:{task.agent_id}:v{task.agent_version}"
        if caller_supplied:
            origin = f"caller:{origin}"
        return self._memory.create_memory(
            principal,
            MemoryCreate(
                category=MemoryCategory.CUSTOMER if subject_ref else MemoryCategory.BUSINESS,
                subject_ref=subject_ref,
                fact_key=f"{prefix}.{key}",
                content=text[:4000],
                # an agent inference is reserved for a trusted execution adapter (none exists yet)
                source_kind=SourceKind.CONVERSATION
                if caller_supplied
                else SourceKind.AGENT_INFERRED,
                source_ref=origin,
            ),
            fence=fence,
        )

    def record_decision(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        *,
        key: str,
        decision: str,
        rationale: str,
        evidence: tuple[str, ...] = (),
        subject_ref: SubjectRef | None = None,
    ) -> Memory:
        text = f"Decision: {decision} | Rationale: {rationale}"
        if evidence:
            text += " | Evidence: " + ", ".join(evidence)
        return self._store(
            principal, task_id, prefix="decision", key=key, text=text, subject_ref=subject_ref
        )

    def record_learning(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        *,
        key: str,
        learning: str,
        evidence: tuple[str, ...],
        subject_ref: SubjectRef | None = None,
    ) -> Memory:
        if not evidence:
            raise ValueError("a learning needs at least one evidence reference")
        text = f"Learning: {learning} | Evidence: " + ", ".join(evidence)
        return self._store(
            principal, task_id, prefix="learning", key=key, text=text, subject_ref=subject_ref
        )


def _uuid(text: str) -> UUID | None:
    try:
        return UUID(text)
    except ValueError:
        return None
