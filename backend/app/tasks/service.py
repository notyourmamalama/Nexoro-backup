"""Task operations for an authorized tenant principal.

The tenant always comes from the verified ``TenantPrincipal``. Access follows the existing role
convention (like conversations): owners and members read and change tasks, viewers get 403. A
missing task, agent, skill or conversation and one of another tenant are the same answer (404); a
request that clashes with state (a bad transition, a disabled agent, a delegation cycle, a reused
idempotency key with a different body) is the generic 409.

Delegation gives an agent no power of its own. The caller is always a verified user, the child
task belongs to the same tenant (the database enforces it too), and the target agent must exist, be
enabled, hold the pinned skill and not already be part of the delegation chain.

Workers act through ``claim``, ``start_step``, ``complete_step``, ``fail_step``, ``complete`` and
``fail``. Everything after ``claim`` is fenced by the claim's attempt number and worker name, so a
stale or duplicate execution gets a conflict and writes nothing. No LLM or tool runs here.
"""

import hashlib
import json
import re
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from app import telemetry
from app.agents.models import Agent, AgentVersionOut
from app.agents.repository import AgentRepository
from app.agents.service import MANAGE_ROLES
from app.core.security.contracts import (
    PermissionDeniedError,
    TenantNotFoundError,
    TenantPrincipal,
    TenantRole,
)
from app.core.security.service_identity import ServicePrincipal
from app.knowledge.retrieval import ContextBuilder
from app.llm.contracts import TIER_RANK, Tier
from app.memory.models import ContextRequest
from app.memory.service import MemoryService
from app.sandbox.desktop import needs_desktop
from app.skills.errors import ConflictError
from app.skills.models import SkillVersionOut
from app.skills.repository import SkillRepository
from app.tasks.models import (
    ACTIVE,
    MAX_DEPTH,
    TERMINAL,
    Approval,
    ApprovalDecision,
    ApprovalOut,
    ApprovalStatus,
    DelegateCreate,
    Event,
    EventOut,
    Origin,
    Step,
    StepCreate,
    StepOut,
    StepStatus,
    Task,
    TaskAssign,
    TaskCancel,
    TaskContext,
    TaskCreate,
    TaskOut,
    TaskStatus,
)
from app.tasks.progress import (
    MAX_ROUNDS,
    Round,
    TaskProgress,
    TaskResult,
    build_progress,
    build_result,
)
from app.tasks.repository import (
    AGENT_STOPPED,
    EXECUTION_STOPPED,
    MAX_ATTEMPTS_CAP,
    TENANT_SUSPENDED,
    NewStep,
    NewTask,
    TaskRepository,
)

# The only tools a service identity may ever put in a task's scope (see create_for_connector).
SERVICE_TASK_TOOLS = frozenset(
    {
        "agentmail.send_message",
        "gmail.send_message",
        "agentidentity.send_message",
        "slack.send_message",
    }
)
# The ONLY tool scope of an agent-less PENDING task a service identity may create (the email-draft
# planner): an unsent draft, guarded by the draft ledger, on a task nobody can claim until a person
# assigns it.
PENDING_CONNECTOR_TOOLS = ("agentidentity.create_draft",)
DEFAULT_LEASE_SECONDS = 60
MAX_LEASE_SECONDS = 3600
RETRY_BASE_SECONDS = 30
RETRY_MAX_SECONDS = 900
MAX_CLAIM_SKIPS = (
    10  # tasks of a disabled agent are failed and skipped, at most this many per claim
)
# shortcut: a role check, not the ``approvals.decide`` permission SECURITY_PLAN AGT-C3 names. The
# frozen ``Permission`` registry has one entry (docs/PHASE2_CONTRACT.md); move this into
# ``app.policy`` once the director amends the contract. Owners only: never members (the dispatcher's
# service identity is a member), never viewers, never an agent (agents have no API path at all).
APPROVER_ROLES = frozenset({TenantRole.OWNER})
REASSIGNABLE = frozenset({TaskStatus.PENDING, TaskStatus.QUEUED, TaskStatus.RETRYING})


def task_out(task: Task) -> TaskOut:
    return TaskOut.model_validate(
        task.model_dump(
            exclude={"tenant_id", "claimed_by", "claim_expires_at", "request_hash", "created_by"}
        )
    )


def approval_out(approval: Approval) -> ApprovalOut:
    return ApprovalOut.model_validate(approval.model_dump(exclude={"tenant_id"}))


def step_out(step: Step) -> StepOut:
    return StepOut.model_validate(step.model_dump(exclude={"tenant_id"}))


def event_out(event: Event) -> EventOut:
    return EventOut.model_validate(event.model_dump(exclude={"tenant_id", "actor_id"}))


def _request_hash(body: TaskCreate, parent_id: UUID | None) -> str:
    canonical = body.model_dump(mode="json", exclude={"idempotency_key"})
    text = json.dumps([canonical, str(parent_id)], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


_DRAFT_KEY = re.compile(r"^email-draft:(?P<event>[0-9a-fA-F-]{36})(?::r\d+)?$")


def _collectable_origin(task: Task) -> bool:
    """Draft tasks that may become proposals: the service identity's (origin ``connector``) and
    the owner sync route's (origin ``api``), the latter ONLY when exactly planner-shaped: key
    ``email-draft:<event id>`` (or a ``:rN`` retry), that event in its input, and a tool scope of
    exactly ``create_draft``. Any other API-created task is never collected."""
    if task.origin is Origin.CONNECTOR:
        return True
    if task.origin is not Origin.API:
        return False
    found = _DRAFT_KEY.match(task.idempotency_key or "")
    inbound = task.input.get("inbound") if isinstance(task.input, dict) else None
    return bool(
        found
        and isinstance(inbound, dict)
        and str(inbound.get("event_id", "")).lower() == found["event"].lower()
        and list(task.tool_scope) == list(PENDING_CONNECTOR_TOOLS)
    )


class TaskService:
    def __init__(
        self,
        repository: TaskRepository,
        agents: AgentRepository,
        skills: SkillRepository,
        memory: MemoryService,
        context: ContextBuilder | None = None,
        on_failed: Callable[[TenantPrincipal, Task, str], None] | None = None,
        screen_review: bool = False,
    ) -> None:
        self._screen_review = screen_review  # the approver can see a waiting screen here
        self._context = context
        self._on_failed = on_failed
        self._repo = repository
        self._agents = agents
        self._skills = skills
        self._memory = memory

    # ------------------------------------------------------------------ checks

    @staticmethod
    def _require_manage(principal: TenantPrincipal) -> None:
        if principal.tenant.role not in MANAGE_ROLES:
            raise PermissionDeniedError

    def _task(self, principal: TenantPrincipal, task_id: UUID) -> Task:
        task = self._repo.get_task(principal, task_id)
        if task is None:
            raise TenantNotFoundError
        return task

    def _usable_agent(self, principal: TenantPrincipal, agent_id: UUID) -> Agent:
        agent = self._agents.get(principal, agent_id)
        if agent is None:
            raise TenantNotFoundError
        if not agent.enabled:
            raise ConflictError
        return agent

    def _pin(self, principal: TenantPrincipal, agent_id: UUID) -> int:
        """The agent's CURRENT published version, or a 409 when it has none: a task is never
        pinned to an unpublished or arbitrary version."""
        current = self._agents.current_version(principal, agent_id)
        if current is None:
            raise ConflictError
        return current.version

    def agent_tier(self, principal: TenantPrincipal, agent_id: UUID) -> Tier:
        """The tier of an agent's CURRENT published version (what a new task would be pinned to)."""
        self._require_manage(principal)
        self._usable_agent(principal, agent_id)
        current = self._agents.current_version(principal, agent_id)
        if current is None:
            raise ConflictError
        return current.tier

    def now(self, principal: TenantPrincipal) -> datetime:
        """The store's current time (deadlines compare with the clock that stamped the rows)."""
        return self._repo.now(principal)

    def agent_skills(self, principal: TenantPrincipal, agent_id: UUID) -> list[str]:
        """Names of the skills assigned to an agent (what a coordinator picks a specialist by)."""
        self._require_manage(principal)
        return sorted(a.skill_name for a in self._skills.list_assignments(principal, agent_id))

    def is_coordinator(self, principal: TenantPrincipal, agent_id: UUID) -> bool:
        """Read live, so a changed designation applies to the very next task or model turn."""
        agent = self._agents.get(principal, agent_id)
        return agent is not None and agent.enabled and agent.coordinator

    def workforce(
        self,
        principal: TenantPrincipal,
        exclude: UUID | None = None,
        coordinators: bool | None = None,
    ) -> list[dict[str, Any]]:
        """The tenant's ENABLED agents with a published version (the only ones a task can be pinned
        to), read from the tenant-scoped repository: an agent of another tenant never appears.
        ``coordinators`` True/False keeps only the coordinators / only the specialists."""
        self._require_manage(principal)
        out: list[dict[str, Any]] = []
        for agent in self._agents.list(principal):
            if coordinators is not None and agent.coordinator != coordinators:
                continue
            current = self._agents.current_version(principal, agent.id)
            if agent.enabled and current is not None and agent.id != exclude:
                out.append(
                    {
                        "id": str(agent.id),
                        "name": agent.name,
                        "description": agent.description,
                        "tier": current.tier,
                    }
                )
        return out

    def _require_skill(
        self,
        principal: TenantPrincipal,
        skill_id: UUID | None,
        version: int | None,
        agent_id: UUID | None,
    ) -> None:
        if skill_id is None or version is None:
            return
        skill = self._skills.get_skill(principal, skill_id)
        if skill is None or self._skills.get_version(principal, skill_id, version) is None:
            raise TenantNotFoundError
        if not skill.enabled:
            raise ConflictError
        if agent_id is not None and not any(
            a.skill_id == skill_id and a.skill.version == version
            for a in self._skills.list_assignments(principal, agent_id)
        ):
            raise ConflictError  # the agent does not hold this pinned version

    def _require_intended(self, principal: TenantPrincipal, task: Task, agent_id: UUID) -> None:
        """A task made FOR one agent (``input.intended_agent_id`` and the tier its model alias came
        from) may go to a different agent only if that agent could have been the intended one: its
        skills cover every tool in the task's scope and its current tier is not below the snapshot
        (the gateway refuses an alias above an agent's tier). The assign route re-checks connection
        grants, and the tool executor always does at run time."""
        intended = task.input.get("intended_agent_id")
        if intended is None or intended == str(agent_id):
            return
        held = {
            ref.name
            for a in self._skills.list_assignments(principal, agent_id)
            for ref in a.skill.required_tools
        }
        current = self._agents.current_version(principal, agent_id)
        snapshot = task.input.get("intended_tier")
        if (
            not set(task.tool_scope) <= held
            or current is None
            or snapshot not in TIER_RANK
            or TIER_RANK[current.tier] < TIER_RANK[snapshot]
        ):
            raise ConflictError

    def _lineage_agents(self, principal: TenantPrincipal, task: Task | None) -> set[UUID]:
        """Agents already working on this task or any ancestor of it."""
        seen: set[UUID] = set()
        for _ in range(MAX_DEPTH + 1):
            if task is None:
                break
            seen |= {a for a in (task.agent_id, task.delegated_by_agent_id) if a is not None}
            task = (
                self._repo.get_task(principal, task.parent_task_id) if task.parent_task_id else None
            )
        return seen

    # ------------------------------------------------------------------ create and delegate

    def create(self, principal: TenantPrincipal, data: TaskCreate) -> Task:
        self._require_manage(principal)
        return self._create(principal, data, parent=None, origin=Origin.API)

    def create_for_connector(
        self,
        service: ServicePrincipal,
        *,
        agent_id: UUID,
        title: str,
        description: str,
        input: dict[str, Any],  # noqa: A002 - the task's own field name
        steps: list[StepCreate],
        idempotency_key: str,
        tool_scope: tuple[str, ...] = (),
        max_attempts: int = 2,
    ) -> Task:
        """The ONE way an unattended connector event becomes a task: for a named agent of the
        service identity's own tenant, origin ``connector``, with an idempotency key so a retry
        returns the same task. The tool scope is empty (deny by default: an inbound message can
        never grant tool access) unless the platform itself names tools from ``SERVICE_TASK_TOOLS``,
        the short fixed list a service identity may ever scope a task to (today: sending one
        approved reply). Even then a human approval of the exact payload gates every call."""
        if not set(tool_scope) <= SERVICE_TASK_TOOLS:
            raise PermissionDeniedError
        return self._create(
            service.principal,
            TaskCreate(
                title=title,
                description=description,
                input=input,
                agent_id=agent_id,
                steps=steps,
                idempotency_key=idempotency_key,
                max_attempts=max_attempts,
                tool_scope=list(tool_scope),
            ),
            parent=None,
            origin=Origin.CONNECTOR,
        )

    def create_approval_holder(
        self,
        service: ServicePrincipal,
        *,
        title: str,
        input: dict[str, Any],  # noqa: A002 - the task's own field name
        idempotency_key: str,
    ) -> Task:
        """A task with NO agent, NO steps and NO tool scope, requested by a service identity so a
        human owner can decide an approval for a platform operation (releasing a phone number).
        No worker can claim it and nothing runs."""
        if not isinstance(service, ServicePrincipal):
            raise TypeError("a verified service identity is required")
        return self._create(
            service.principal,
            TaskCreate(title=title, input=input, idempotency_key=idempotency_key),
            parent=None,
            origin=Origin.CONNECTOR,
        )

    def create_pending_for_connector(
        self,
        service: ServicePrincipal,
        *,
        title: str,
        description: str,
        input: dict[str, Any],  # noqa: A002 - the task's own field name
        steps: list[StepCreate],
        idempotency_key: str,
        tool_scope: list[str],
        max_attempts: int = 3,
    ) -> Task:
        """S4-T21, the second of the two service-only paths: a PENDING task with NO agent (so no
        worker can claim it; a person assigns it, and the assignment, skill, grant and mailbox
        checks apply then), origin ``connector``, own tenant, idempotent by key. The tool scope
        must be EXACTLY ``PENDING_CONNECTOR_TOOLS``: any other scope, empty or wider, is refused,
        so an inbound email can never widen it."""
        if not isinstance(service, ServicePrincipal):
            raise TypeError("a verified service identity is required")
        if tuple(tool_scope) != PENDING_CONNECTOR_TOOLS:
            raise PermissionDeniedError
        return self._create(
            service.principal,
            TaskCreate(
                title=title,
                description=description,
                input=input,
                agent_id=None,
                steps=steps,
                idempotency_key=idempotency_key,
                max_attempts=max_attempts,
                tool_scope=list(tool_scope),
            ),
            parent=None,
            origin=Origin.CONNECTOR,
        )

    def completed_draft_tasks(
        self, service: ServicePrincipal, limit: int = 100
    ) -> list[tuple[Task, dict[str, Any]]]:
        """(task, the exact draft content) of this tenant's COMPLETED Agent Identity draft tasks:
        the content the provider received, kept in the step's tool-call record, for the platform
        to make reviewable. Read-only."""
        found: list[tuple[Task, dict[str, Any]]] = []
        for task in self._repo.list_tasks(
            service.principal,
            status=TaskStatus.COMPLETED,
            agent_id=None,
            parent_task_id=None,
            limit=limit,
        ):
            if (
                task.agent_id is None
                or not (task.idempotency_key or "").startswith("email-draft:")
                or not _collectable_origin(task)
            ):
                continue
            snapshot: dict[str, Any] | None = None
            for step in self._repo.list_steps(service.principal, task.id):
                for call in (step.output or {}).get("tool_calls", []):
                    result = call.get("result") if isinstance(call, dict) else None
                    if (
                        call.get("tool_id") == PENDING_CONNECTOR_TOOLS[0]
                        and isinstance(result, dict)
                        and isinstance(result.get("snapshot"), dict)
                    ):
                        snapshot = result["snapshot"]
            if snapshot is not None:
                found.append((task, snapshot))
        return found

    def completed_inbound_tasks(
        self, service: ServicePrincipal, limit: int = 100
    ) -> list[tuple[Task, str]]:
        """(task, the model's final text) of this tenant's COMPLETED inbound-email tasks: the
        proposed replies waiting to be turned into reviewable records. Read-only, own tenant."""
        done = self._repo.list_tasks(
            service.principal,
            status=TaskStatus.COMPLETED,
            agent_id=None,
            parent_task_id=None,
            limit=limit,
        )

        def final_text(task: Task) -> tuple[str, bool]:
            """(the last model text, whether the task handed work to specialists)."""
            text, delegated = "", False
            for step in self._repo.list_steps(service.principal, task.id):
                if step.output and isinstance(step.output.get("text"), str):
                    text = step.output["text"]
                delegated = delegated or bool(step.output and "delegation" in step.output)
            return text, delegated

        consolidated = {
            t.input["synthesis_of"]: t for t in done if isinstance(t.input.get("synthesis_of"), str)
        }
        found: list[tuple[Task, str]] = []
        for task in done:
            if task.origin is not Origin.CONNECTOR or "inbound" not in task.input:
                continue
            text, delegated = final_text(task)
            if delegated:  # the Lead delegated: the reply is the consolidation
                later = consolidated.get(str(task.id))
                if later is None:
                    continue  # not finished yet: nothing to propose, try again next pass
                text = final_text(later)[0]
            found.append((task, text))
        return found

    def connector_task_outcome(
        self, service: ServicePrincipal, task_id: UUID
    ) -> tuple[Task, dict[str, Any]] | None:
        """A connector task and its last tool-call result (None if absent or another tenant's)."""
        task = self._repo.get_task(service.principal, task_id)
        if task is None or task.origin is not Origin.CONNECTOR:
            return None
        result: dict[str, Any] = {}
        for step in self._repo.list_steps(service.principal, task_id):
            if step.output and isinstance(step.output.get("result"), dict):
                result = step.output["result"]
        return task, result

    def delegate(self, principal: TenantPrincipal, parent_id: UUID, data: DelegateCreate) -> Task:
        """The parent's agent hands work to ANOTHER agent of the same tenant as a child task."""
        self._require_manage(principal)
        parent = self._task(principal, parent_id)
        if parent.status not in ACTIVE or parent.agent_id is None or parent.depth >= MAX_DEPTH:
            raise ConflictError
        if data.agent_id in self._lineage_agents(principal, parent):
            raise ConflictError  # itself, or an agent further up the chain: a delegation cycle
        if not set(data.tool_scope) <= set(parent.tool_scope):
            raise ConflictError  # a child can never be allowed more than its parent (PIB-1)
        return self._create(principal, data, parent=parent, origin=Origin.DELEGATION)

    def _create(
        self, principal: TenantPrincipal, data: TaskCreate, *, parent: Task | None, origin: Origin
    ) -> Task:
        pinned: int | None = None
        if data.agent_id is not None:
            self._usable_agent(principal, data.agent_id)
            pinned = self._pin(principal, data.agent_id)  # a delegate gets ITS current version now
        self._require_skill(principal, data.skill_id, data.skill_version, data.agent_id)
        if data.conversation_id is not None:
            self._memory.get_conversation(principal, data.conversation_id)  # 404 unless its own
        digest = _request_hash(data, parent.id if parent else None)
        if data.idempotency_key is not None:
            existing = self._repo.find_by_key(principal, data.idempotency_key)
            if existing is not None:
                return self._replay(existing, digest)
        new = NewTask(
            id=uuid4(),
            title=data.title,
            description=data.description,
            input=data.input,
            priority=data.priority,
            status=TaskStatus.QUEUED if data.agent_id else TaskStatus.PENDING,
            agent_id=data.agent_id,
            agent_version=pinned,
            skill_id=data.skill_id,
            skill_version=data.skill_version,
            subject_ref=data.subject_ref,
            conversation_id=data.conversation_id,
            parent_task_id=parent.id if parent else None,
            delegated_by_agent_id=parent.agent_id if parent else None,
            depth=parent.depth + 1 if parent else 0,
            origin=origin,
            max_attempts=data.max_attempts,
            tool_scope=list(data.tool_scope),
            idempotency_key=data.idempotency_key,
            request_hash=digest,
        )
        steps = [
            NewStep(uuid4(), i, s.title, None, s.input) for i, s in enumerate(data.steps, start=1)
        ]
        try:
            return self._created(principal, self._repo.insert_task(principal, new, steps))
        except ConflictError:
            if data.idempotency_key is None:
                raise
            raced = self._repo.find_by_key(
                principal, data.idempotency_key
            )  # a parallel request won
            if raced is None:
                raise
            return self._replay(raced, digest)

    @staticmethod
    def _created(principal: TenantPrincipal, task: Task) -> Task:
        telemetry.count("nexoro.tasks.created", origin=task.origin)
        telemetry.log(
            "task.created",
            tenant_id=principal.tenant.tenant_id,
            task_id=task.id,
            agent_id=task.agent_id,
            origin=task.origin,
        )
        return task

    @staticmethod
    def _replay(existing: Task, digest: str) -> Task:
        if existing.request_hash != digest:
            raise ConflictError  # the key was used for a different request
        return existing

    # ------------------------------------------------------------------ read

    def find_by_idempotency_key(self, principal: TenantPrincipal, key: str) -> Task | None:
        """The tenant's task created with this idempotency key, if any."""
        self._require_manage(principal)
        return self._repo.find_by_key(principal, key)

    def get(self, principal: TenantPrincipal, task_id: UUID) -> Task:
        self._require_manage(principal)
        return self._task(principal, task_id)

    def watched(self, principal: TenantPrincipal, task_id: UUID) -> Task:
        """The desktop task whose screen this person may watch while the agent works (S7-T03) or a
        person has paused it (S7-T07). Changes nothing."""
        task = self.get(principal, task_id)
        if task.status not in (TaskStatus.RUNNING, TaskStatus.PAUSED) or not needs_desktop(
            task.tool_scope
        ):
            raise ConflictError
        return task

    # ------------------------------------------------------------------ pause and control

    def pausable(self, principal: TenantPrincipal, task_id: UUID) -> Task:
        """The running desktop task this person may ask to pause (owners and members). The worker
        pauses it (``pause_claimed``) once the action under way has ended."""
        task = self.watched(principal, task_id)
        if task.status is not TaskStatus.RUNNING or task.attempts >= MAX_ATTEMPTS_CAP:
            raise ConflictError  # each pause takes one more attempt, up to the database's limit
        return task

    def controller(self, principal: TenantPrincipal, task_id: UUID) -> UUID | None:
        """Who holds the computer of this task now; None unless it is paused."""
        if self.get(principal, task_id).status is not TaskStatus.PAUSED:
            return None
        return self._repo.controller(principal, task_id)

    def _not_stopped(self, principal: TenantPrincipal, task: Task) -> None:
        """A staff stop binds people too (S7-T08): nobody uses or hands back a stopped agent's
        computer."""
        if self.stop_reason(principal, task.agent_id) is not None:
            raise ConflictError

    def take_control(self, principal: TenantPrincipal, task_id: UUID) -> None:
        """Only an owner, as for approving an agent's click: nobody gets around that approval."""
        if principal.tenant.role not in APPROVER_ROLES:
            raise PermissionDeniedError
        self._not_stopped(principal, self._task(principal, task_id))
        if not self._repo.take_control(principal, task_id):
            raise ConflictError

    def owned(self, principal: TenantPrincipal, task_id: UUID) -> Task:
        """The task, for an owner only: who may delete its pictures early (S7-T05)."""
        if principal.tenant.role not in APPROVER_ROLES:
            raise PermissionDeniedError
        return self._task(principal, task_id)

    def record_control(self, principal: TenantPrincipal, task_id: UUID, **action: object) -> Task:
        """Written BEFORE the action is sent: no record, no action."""
        if principal.tenant.role not in APPROVER_ROLES:
            raise PermissionDeniedError
        task = self._task(principal, task_id)
        self._not_stopped(principal, task)
        if not self._repo.record_control(principal, task_id, **action):
            raise ConflictError
        return task

    def resume(self, principal: TenantPrincipal, task_id: UUID) -> Task:
        """The agent goes on. Whoever holds the computer gives it back with this; nobody else."""
        self._not_stopped(principal, self.get(principal, task_id))
        queued = self._repo.resume_paused(principal, task_id)
        if queued is None:
            raise ConflictError
        return queued

    def was_resumed(self, principal: TenantPrincipal, task_id: UUID) -> bool:
        """This attempt goes on after a pause, so it needs the machine that was kept for it."""
        self._require_manage(principal)
        return self._repo.was_resumed(principal, task_id)

    def pause_claimed(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        *,
        attempt: int,
        worker: str,
        by: UUID,
        seconds: int,
    ) -> None:
        """The worker gives up its claim because ``by`` asked for a pause. A lost one conflicts."""
        self._require_manage(principal)
        if not self._repo.pause_for_person(
            principal, task_id, attempt=attempt, worker=worker, by=by, seconds=seconds
        ):
            raise ConflictError

    def list_tasks(
        self,
        principal: TenantPrincipal,
        *,
        status: TaskStatus | None = None,
        agent_id: UUID | None = None,
        parent_task_id: UUID | None = None,
        limit: int = 50,
        statuses: Sequence[TaskStatus] = (),
        customer_only: bool = False,
        search: str = "",
        before: UUID | None = None,
    ) -> list[Task]:
        self._require_manage(principal)
        return self._repo.list_tasks(
            principal,
            status=status,
            agent_id=agent_id,
            parent_task_id=parent_task_id,
            limit=limit,
            statuses=statuses,
            customer_only=customer_only,
            search=search,
            before=before,
        )

    def steps(self, principal: TenantPrincipal, task_id: UUID) -> list[Step]:
        self._require_manage(principal)
        self._task(principal, task_id)
        return self._repo.list_steps(principal, task_id)

    def _rounds(
        self, principal: TenantPrincipal, task_id: UUID
    ) -> tuple[list[Round], dict[UUID, str]]:
        """The task, its delegated children and the consolidation after them; a reassessing
        consolidation may delegate again, so follow it (bounded)."""
        current = self._task(principal, task_id)
        rounds: list[Round] = []
        for _ in range(MAX_ROUNDS):
            children = self._repo.list_tasks(
                principal, status=None, agent_id=None, parent_task_id=current.id, limit=50
            )
            consolidation = self._repo.find_by_key(principal, f"synth:{current.id}")
            steps = {
                t.id: self._repo.list_steps(principal, t.id)
                for t in (current, *children, *([consolidation] if consolidation else []))
            }
            rounds.append(Round(current, children, consolidation, steps))
            if consolidation is None or consolidation.status is not TaskStatus.COMPLETED:
                break
            current = consolidation
        names: dict[UUID, str] = {}
        for r in rounds:
            for t in (r.task, *r.children):
                if (
                    t.agent_id
                    and t.agent_id not in names
                    and (a := self._agents.get(principal, t.agent_id))
                ):
                    names[t.agent_id] = a.name
        return rounds, names

    def progress(self, principal: TenantPrincipal, task_id: UUID) -> TaskProgress:
        self._require_manage(principal)
        rounds, names = self._rounds(principal, task_id)
        return build_progress(rounds, names)

    def result(self, principal: TenantPrincipal, task_id: UUID) -> TaskResult:
        self._require_manage(principal)
        rounds, names = self._rounds(principal, task_id)
        return build_result(rounds, names)

    def events(
        self, principal: TenantPrincipal, task_id: UUID, *, after_seq: int = 0, limit: int = 100
    ) -> list[Event]:
        self._require_manage(principal)
        self._task(principal, task_id)
        return self._repo.list_events(principal, task_id, after_seq=after_seq, limit=limit)

    def _question(self, principal: TenantPrincipal, task: Task) -> str:
        """What to search the company's knowledge for: the person's own words where the task has
        them (a chat task's title holds only the first 60 characters), else its title and text."""
        goal = task.input.get("goal")  # the Lead's final answer: the original request
        if isinstance(goal, str) and goal.strip():
            return goal
        own = f"{task.title} {task.description}"
        delegation = task.input.get("delegation")
        asked = delegation.get("goal") if isinstance(delegation, dict) else None
        if isinstance(asked, str):
            return f"{own} {asked}"
        if not task.description:
            for step in self._repo.list_steps(principal, task.id):
                model = step.input.get("model")
                prompt = model.get("prompt") if isinstance(model, dict) else None
                if isinstance(prompt, str) and prompt.strip():
                    return prompt
        return own

    def resolve(self, principal: TenantPrincipal, task_id: UUID) -> TaskContext:
        """What a worker needs, read from the services that own it: the PINNED skill version and
        the memory context for the task's subject and conversation. Nothing is copied."""
        self._require_manage(principal)
        task = self._task(principal, task_id)
        skill: SkillVersionOut | None = None
        if task.skill_id is not None and task.skill_version is not None:
            version = self._skills.get_version(principal, task.skill_id, task.skill_version)
            if version is not None:
                skill = SkillVersionOut.model_validate(version.model_dump(exclude={"tenant_id"}))
        memory = self._memory.context(
            principal,
            ContextRequest(
                agent_id=task.agent_id,
                conversation_id=task.conversation_id,
                subject_ref=task.subject_ref,
            ),
        )
        agent: AgentVersionOut | None = None
        if task.agent_id is not None:
            if task.agent_version is None:
                raise TenantNotFoundError  # an unpinned task is never run against another version
            pinned = self._agents.get_version(principal, task.agent_id, task.agent_version)
            if pinned is None:
                raise TenantNotFoundError
            agent = AgentVersionOut(
                agent_id=pinned.agent_id,
                version=pinned.version,
                instructions=pinned.instructions,
                tier=pinned.tier,
                created_at=pinned.created_at,
                current=False,  # the pin, not necessarily the current version
            )
        knowledge = (
            self._context.build(
                principal,
                self._question(principal, task),
                subject_ref=task.subject_ref,
                conversation_id=task.conversation_id,
                task_id=task.id,
                identity=agent,
            )
            if self._context is not None
            else None
        )
        return TaskContext(
            task=task_out(task), agent=agent, skill=skill, memory=memory, knowledge=knowledge
        )

    # ------------------------------------------------------------------ assign and cancel

    def assign(self, principal: TenantPrincipal, task_id: UUID, data: TaskAssign) -> Task:
        self._require_manage(principal)
        task = self._task(principal, task_id)
        if task.status not in REASSIGNABLE:
            raise ConflictError  # a running task is not moved under its worker
        self._usable_agent(principal, data.agent_id)
        self._require_skill(principal, task.skill_id, task.skill_version, data.agent_id)
        self._require_intended(principal, task, data.agent_id)
        parent = (
            self._repo.get_task(principal, task.parent_task_id) if task.parent_task_id else None
        )
        if data.agent_id in self._lineage_agents(principal, parent):
            raise ConflictError  # a child may not go back to an agent above it
        # the same agent keeps its pin; a different agent is pinned to ITS current version
        keep = data.agent_id == task.agent_id and task.agent_version is not None
        pinned = task.agent_version if keep else self._pin(principal, data.agent_id)
        assigned = self._repo.assign(principal, task_id, data.agent_id, pinned)
        if assigned is None:
            raise ConflictError  # it moved on (claimed or cancelled) while we were looking
        return assigned

    def cancel(self, principal: TenantPrincipal, task_id: UUID, data: TaskCancel) -> Task:
        self._require_manage(principal)
        task = self._task(principal, task_id)
        if task.status in TERMINAL:
            raise ConflictError
        cancelled = {t.id: t for t in self._repo.cancel_tree(principal, task_id, data.reason)}
        if task_id not in cancelled:
            raise ConflictError  # it ended while we were looking
        telemetry.count("nexoro.tasks.finished", outcome="cancelled")
        return cancelled[task_id]

    # ------------------------------------------------------------------ workers

    def _notify_failed(self, principal: TenantPrincipal, tasks: list[Task]) -> None:
        """Tell the failure observer about tasks that just ended FAILED; never raises."""
        for task in tasks:
            if task.status is TaskStatus.FAILED and self._on_failed is not None:
                try:
                    self._on_failed(principal, task, task.error_code or "task_failed")
                except Exception:  # best effort: never break the claim
                    telemetry.count("nexoro.tasks.failure_hook_failed")

    def _tasks_of(self, principal: TenantPrincipal, task_id: UUID) -> list[Task]:
        task = self._repo.get_task(principal, task_id)
        return [task] if task is not None else []

    def settle_expired(self, principal: TenantPrincipal) -> int:
        """Settle claims whose lease lapsed (retry while attempts remain, else failed) without
        taking a task: what ``claim`` does first, for a caller that needs only that."""
        self._require_manage(principal)
        if self._repo.tenant_suspended(principal):
            return 0  # the database already ended its running tasks; nothing here may be relabelled
        expired = self._repo.expire_leases(principal)
        self._notify_failed(principal, expired)
        return len(expired)

    def claim(
        self,
        principal: TenantPrincipal,
        worker: str,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
    ) -> Task | None:
        """Take the next runnable task of this tenant, or None. Lapsed claims are settled first.
        A task whose agent is missing or disabled is failed (not retried) and skipped."""
        self._require_manage(principal)
        if not worker or not 1 <= lease_seconds <= MAX_LEASE_SECONDS:
            raise ValueError("a worker name and a lease of 1 to 3600 seconds are required")
        if self._repo.tenant_suspended(principal):
            return None  # staff stopped this tenant (S5-T11): no claim, and nothing else is touched
        self._notify_failed(principal, self._repo.expire_leases(principal))
        if self._repo.execution_stopped(principal):
            return None  # all execution is stopped (S5-T11); lapsed leases above ended for good
        # a waiting task whose approval lapsed fails
        self._notify_failed(principal, self._repo.expire_approvals(principal))
        for _ in range(MAX_CLAIM_SKIPS):
            task = self._repo.claim_next(principal, worker, lease_seconds)
            if task is None or task.agent_id is None:
                return task
            agent = self._agents.get(principal, task.agent_id)
            pinned_ok = (
                task.agent_version is not None
                and self._agents.get_version(principal, task.agent_id, task.agent_version)
                is not None
            )
            if agent is not None and agent.enabled and not pinned_ok:
                gone = self._repo.finish(
                    principal,
                    task.id,
                    attempt=task.attempts,
                    worker=worker,
                    new=TaskStatus.FAILED,
                    output=None,
                    error_code="agent_version_unavailable",
                    error_message="the pinned agent version is missing",
                    retry_in=None,
                )
                self._notify_failed(principal, [gone] if gone is not None else [])
                continue  # never run it against another version
            if agent is not None and agent.enabled:
                telemetry.count("nexoro.tasks.claimed")
                telemetry.log(
                    "task.claimed",
                    tenant_id=principal.tenant.tenant_id,
                    task_id=task.id,
                    agent_id=task.agent_id,
                    attempt=task.attempts,
                    worker=worker,
                )
                return task
            unavailable = self._repo.finish(
                principal,
                task.id,
                attempt=task.attempts,
                worker=worker,
                new=TaskStatus.FAILED,
                output=None,
                error_code="agent_unavailable",
                error_message="the assigned agent is missing or disabled",
                retry_in=None,
            )
            self._notify_failed(principal, [unavailable] if unavailable is not None else [])
        return None

    def tenant_suspended(self, principal: TenantPrincipal) -> bool:
        """True while staff have suspended this tenant (S5-T11). The database ends the tenant's
        running tasks as ``tenant_suspended`` at that moment and refuses every tenant write
        meanwhile, so a worker only needs to ask, then stop. A provider call already sent stays."""
        return self._repo.tenant_suspended(principal)

    def execution_stopped(self, principal: TenantPrincipal) -> bool:
        """True while staff have stopped ALL execution (S5-T11 slice 3). Workers ask, finish nothing
        new and write the ``execution_stopped`` outcome for the task they hold."""
        return self._repo.execution_stopped(principal)

    def stop_reason(self, principal: TenantPrincipal, agent_id: UUID | None = None) -> str | None:
        """Why staff stopped this work, in precedence order: all execution, then the tenant, then
        the agent. ``None`` when nothing is stopped. Callers must treat an error as "unknown"."""
        if self._repo.execution_stopped(principal):
            return EXECUTION_STOPPED
        if self._repo.tenant_suspended(principal):
            return TENANT_SUSPENDED
        if agent_id is not None and self._repo.agent_stopped(principal, agent_id):
            return AGENT_STOPPED
        return None

    def agent_stopped(self, principal: TenantPrincipal, agent_id: UUID) -> bool:
        """True while staff have stopped this agent (S5-T11 slice 2). The database has already
        ended its running tasks as ``agent_stopped`` and refuses its claims and renewals; a worker
        asks, then stops without writing. Other agents of the tenant are unaffected."""
        return self._repo.agent_stopped(principal, agent_id)

    def renew_lease(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        *,
        attempt: int,
        worker: str,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
    ) -> bool:
        """Heartbeat: extend this worker's live claim. False: it is no longer the holder."""
        self._require_manage(principal)
        if not worker or not 1 <= lease_seconds <= MAX_LEASE_SECONDS:
            raise ValueError("a worker name and a lease of 1 to 3600 seconds are required")
        return self._repo.renew_lease(
            principal, task_id, attempt=attempt, worker=worker, lease_seconds=lease_seconds
        )

    def await_approval(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        *,
        attempt: int,
        worker: str,
        approval_id: UUID,
    ) -> str:
        """Pause the claimed task before its protected action ("paused"), unless the approval was
        decided meanwhile ("approved", "rejected", "stale"). A lost claim is a conflict."""
        self._require_manage(principal)
        outcome = self._repo.pause_for_approval(
            principal, task_id, attempt=attempt, worker=worker, approval_id=approval_id
        )
        if outcome is None:
            raise ConflictError
        return outcome

    # ------------------------------------------------------------------ approvals (PIB-5)

    def list_approvals(
        self,
        principal: TenantPrincipal,
        *,
        status: ApprovalStatus | None = None,
        task_id: UUID | None = None,
        limit: int = 50,
    ) -> list[Approval]:
        self._require_manage(principal)
        return self._repo.list_approvals(principal, status=status, task_id=task_id, limit=limit)

    def get_approval(self, principal: TenantPrincipal, approval_id: UUID) -> Approval:
        self._require_manage(principal)
        approval = self._repo.get_approval(principal, approval_id)
        if approval is None:
            raise TenantNotFoundError
        return approval

    def approve(
        self,
        principal: TenantPrincipal,
        approval_id: UUID,
        data: ApprovalDecision,
        *,
        from_inbox: bool = False,
    ) -> Approval:
        """``from_inbox``: the general approval route, which skips an email's review checks."""
        return self._decide(principal, approval_id, data, approve=True, from_inbox=from_inbox)

    def reject(
        self, principal: TenantPrincipal, approval_id: UUID, data: ApprovalDecision
    ) -> Approval:
        return self._decide(principal, approval_id, data, approve=False)

    def _decidable(self, principal: TenantPrincipal, approval_id: UUID) -> Approval:
        """Only for a human owner of the SAME tenant (AGT-C3, AGT-T4), never whose call it is."""
        if principal.tenant.role not in APPROVER_ROLES:
            raise PermissionDeniedError
        approval = self._repo.get_approval(principal, approval_id)
        if approval is None:
            raise TenantNotFoundError
        if approval.requested_by == principal.user_id:
            raise PermissionDeniedError  # nobody approves their own restricted action
        return approval

    def waiting_screen(self, principal: TenantPrincipal, approval_id: UUID) -> Approval:
        """The approval whose screen this person may look at: one they could decide, that still
        waits and is bound to a session. Changes nothing."""
        approval = self._decidable(principal, approval_id)
        bound = approval.tool_id.startswith("computer.") and "screen" in approval.payload
        if approval.status is not ApprovalStatus.PENDING or not bound:
            raise ConflictError
        return approval

    def _decide(
        self,
        principal: TenantPrincipal,
        approval_id: UUID,
        data: ApprovalDecision,
        *,
        approve: bool,
        from_inbox: bool = False,
    ) -> Approval:
        """Only for the exact payload they were shown. A second, late, expired, revoked or stale
        decision is a conflict that changes nothing."""
        approval = self._decidable(principal, approval_id)
        if from_inbox and any(
            (t.idempotency_key or "").startswith("reply:")
            for t in self._tasks_of(principal, approval.task_id)
        ):
            raise ConflictError  # an email is approved on its review (thread and agent checks)
        if approve and approval.tool_id.startswith("computer.") and not self._screen_review:
            raise ConflictError  # its screen cannot be shown here (S4-T17): reject only
        if data.payload_digest != approval.payload_digest:
            raise ConflictError  # a decision about some other payload (AGT-T5)
        decided = self._repo.decide_approval(
            principal, approval_id, approve=approve, reason=data.reason
        )
        if decided is None or not approve:
            # a rejection fails the task, and a decision that found the approval LAPSED failed it
            # on the way: either way its conversation must hear of it (the event is idempotent)
            self._notify_failed(principal, self._tasks_of(principal, approval.task_id))
        if decided is None:
            raise ConflictError
        decision = "approved" if approve else "rejected"
        telemetry.count("nexoro.approvals.decided", decision=decision, tool_id=decided.tool_id)
        if decided.decided_at is not None:  # how long the human took, by the store's clock
            waited = (decided.decided_at - decided.created_at).total_seconds() * 1000
            telemetry.observe("nexoro.approval.wait_ms", waited, decision=decision)
        telemetry.log(
            "approval.decided",
            tenant_id=principal.tenant.tenant_id,
            task_id=decided.task_id,
            approval_id=decided.id,
            decision=decision,
        )
        return decided

    def revoke_approval(self, principal: TenantPrincipal, approval_id: UUID) -> Approval:
        """Withdraw consent that was given but not yet used."""
        if principal.tenant.role not in APPROVER_ROLES:
            raise PermissionDeniedError
        if self._repo.get_approval(principal, approval_id) is None:
            raise TenantNotFoundError
        revoked = self._repo.revoke_approval(principal, approval_id)
        if revoked is None:
            raise ConflictError
        return revoked

    def start_step(
        self, principal: TenantPrincipal, task_id: UUID, step_id: UUID, *, attempt: int, worker: str
    ) -> Step:
        self._require_manage(principal)
        steps = self._repo.list_steps(principal, task_id)
        step = next((s for s in steps if s.id == step_id), None)
        if step is None:
            raise TenantNotFoundError
        if any(
            s.step_order < step.step_order and s.status is not StepStatus.COMPLETED for s in steps
        ):
            raise ConflictError  # steps run in order
        return self._move_step(
            principal, task_id, step_id, attempt, worker, StepStatus.PENDING, StepStatus.RUNNING
        )

    def complete_step(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        step_id: UUID,
        *,
        attempt: int,
        worker: str,
        output: dict[str, Any],
    ) -> Step:
        self._require_manage(principal)
        return self._move_step(
            principal,
            task_id,
            step_id,
            attempt,
            worker,
            StepStatus.RUNNING,
            StepStatus.COMPLETED,
            output=output,
        )

    def fail_step(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        step_id: UUID,
        *,
        attempt: int,
        worker: str,
        error_code: str,
        error_message: str,
    ) -> Step:
        self._require_manage(principal)
        return self._move_step(
            principal,
            task_id,
            step_id,
            attempt,
            worker,
            StepStatus.RUNNING,
            StepStatus.FAILED,
            error_code=error_code,
            error_message=error_message,
        )

    def _move_step(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        step_id: UUID,
        attempt: int,
        worker: str,
        expected: StepStatus,
        new: StepStatus,
        *,
        output: dict[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> Step:
        moved = self._repo.move_step(
            principal,
            task_id,
            step_id,
            attempt=attempt,
            worker=worker,
            expected=expected,
            new=new,
            output=output,
            error_code=error_code,
            error_message=error_message,
        )
        if moved is None:
            raise ConflictError  # not running under this claim, or the step is not in that state
        return moved

    def complete(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        *,
        attempt: int,
        worker: str,
        output: dict[str, Any],
    ) -> Task:
        self._require_manage(principal)
        self._task(principal, task_id)
        if any(
            s.status is not StepStatus.COMPLETED for s in self._repo.list_steps(principal, task_id)
        ):
            raise ConflictError  # every step must have finished
        return self._finish(
            principal, task_id, attempt, worker, TaskStatus.COMPLETED, output=output
        )

    def fail(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        *,
        attempt: int,
        worker: str,
        error_code: str,
        error_message: str,
        retryable: bool = True,
    ) -> Task:
        """Record a failed attempt: retrying with backoff while attempts remain, else failed."""
        self._require_manage(principal)
        task = self._task(principal, task_id)
        retry = retryable and attempt < task.max_attempts
        delay = min(RETRY_BASE_SECONDS * 2 ** max(attempt - 1, 0), RETRY_MAX_SECONDS)
        return self._finish(
            principal,
            task_id,
            attempt,
            worker,
            TaskStatus.RETRYING if retry else TaskStatus.FAILED,
            error_code=error_code,
            error_message=error_message,
            retry_in=delay if retry else None,
        )

    def _finish(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        attempt: int,
        worker: str,
        new: TaskStatus,
        *,
        output: dict[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        retry_in: int | None = None,
    ) -> Task:
        finished = self._repo.finish(
            principal,
            task_id,
            attempt=attempt,
            worker=worker,
            new=new,
            output=output,
            error_code=error_code,
            error_message=error_message,
            retry_in=retry_in,
        )
        if finished is None:
            raise ConflictError  # cancelled, timed out or claimed by another worker: no write
        return finished
