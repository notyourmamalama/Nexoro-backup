"""Tasks, steps, events and the lifecycle rules that every repository shares.

Lifecycle (``ALLOWED`` is the only table; a move not in it is a ``ConflictError``)::

    pending -> queued -> running -> completed
                 ^          |  \\-> failed          (retries exhausted, or not retryable)
                 |          \\---> retrying -> running   (a worker claims it again)
    any non-terminal state -> cancelled

``completed``, ``failed`` and ``cancelled`` are terminal. A task is ``pending`` until it has an
assigned agent; assigning one queues it. Nothing here carries a tenant in a request: the tenant
always comes from the verified principal.

A task holds REFERENCES, not copies: the assigned agent, the pinned skill version, the memory
subject and the conversation. Skill instructions and memory records are read from their own
services when a worker resolves the task (``TaskService.resolve``).
"""

import json
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from app.agents.models import AgentVersionOut
from app.continuity.models import ProposalSpec
from app.knowledge.models import ContextPackage
from app.llm.contracts import ModelStepSpec
from app.memory.models import ContextBundle
from app.sandbox.browser_driver import plain_text
from app.skills.models import SkillVersionOut, ToolName

MAX_PAYLOAD_BYTES = 20_000
MAX_STEPS = 20
MAX_DEPTH = 3  # a root task is depth 0; a delegation chain may go three levels deep
MAX_ATTEMPTS = 10
MAX_TOOL_SCOPE = 20
SUBJECT_PATTERN = r"^[A-Za-z0-9._:@-]{1,128}$"

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Description = Annotated[str, StringConstraints(max_length=2000)]
SubjectRef = Annotated[str, StringConstraints(pattern=SUBJECT_PATTERN)]
IdempotencyKey = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._:-]{1,128}$")]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
ErrorCode = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")]
ErrorMessage = Annotated[str, StringConstraints(max_length=1000)]


def _plain_json_object(value: dict[str, Any]) -> dict[str, Any]:
    try:
        size = len(json.dumps(value, separators=(",", ":"), allow_nan=False))
    except (TypeError, ValueError):
        raise ValueError("payload must be plain JSON") from None
    if size > MAX_PAYLOAD_BYTES:
        raise ValueError(f"payload is limited to {MAX_PAYLOAD_BYTES} bytes")
    return value


Payload = Annotated[dict[str, Any], AfterValidator(_plain_json_object)]


class PublicValidationError(ValueError):
    """A refusal whose message is fixed platform text, so the API may show it. Never put anything
    that was submitted into it: every other validation message is withheld from the caller."""


class TaskStatus(StrEnum):
    PENDING = "pending"
    QUEUED = "queued"
    RUNNING = "running"
    RETRYING = "retrying"
    AWAITING_APPROVAL = "awaiting_approval"  # paused before a sensitive action (PIB-5)
    PAUSED = "paused"  # by a person, who may use its computer (S7-T06); until ``available_at``
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class StepStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class EventType(StrEnum):
    CREATED = "task.created"
    ASSIGNED = "task.assigned"
    QUEUED = "task.queued"
    STARTED = "task.started"
    COMPLETED = "task.completed"
    FAILED = "task.failed"
    RETRYING = "task.retrying"
    CANCELLED = "task.cancelled"
    DELEGATED = "task.delegated"
    STEP_STARTED = "step.started"
    STEP_COMPLETED = "step.completed"
    STEP_FAILED = "step.failed"
    AWAITING_APPROVAL = "task.awaiting_approval"
    APPROVAL_REQUESTED = "approval.requested"
    APPROVAL_APPROVED = "approval.approved"
    APPROVAL_REJECTED = "approval.rejected"
    APPROVAL_CONSUMED = "approval.consumed"
    APPROVAL_EXPIRED = "approval.expired"
    APPROVAL_REVOKED = "approval.revoked"
    PAUSED = "task.paused"
    RESUMED = "task.resumed"
    CONTROL_TAKEN = "control.taken"  # the actor holds the computer until it is returned
    CONTROL_ACTION = "control.action"  # what they did there, never the text they typed
    CONTROL_RETURNED = "control.returned"
    AGENT_ACTION = "agent.action"  # what the agent did on its computer, never the text it typed
    PICTURES_DELETED = "pictures.deleted"  # by an owner, before their time


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"  # usable once, before it expires
    REJECTED = "rejected"
    CONSUMED = "consumed"  # used by exactly one execution
    EXPIRED = "expired"
    REVOKED = "revoked"  # withdrawn after approval, or the task was cancelled


class Origin(StrEnum):
    API = "api"
    DELEGATION = "delegation"
    CONNECTOR = "connector"  # reserved: nothing creates connector tasks yet


TERMINAL = frozenset({TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED})
ACTIVE = frozenset(set(TaskStatus) - TERMINAL)
ALLOWED: dict[TaskStatus, frozenset[TaskStatus]] = {
    TaskStatus.PENDING: frozenset({TaskStatus.QUEUED, TaskStatus.CANCELLED}),
    TaskStatus.QUEUED: frozenset({TaskStatus.RUNNING, TaskStatus.CANCELLED}),
    TaskStatus.RUNNING: frozenset(
        {
            TaskStatus.COMPLETED,
            TaskStatus.FAILED,
            TaskStatus.RETRYING,
            TaskStatus.AWAITING_APPROVAL,
            TaskStatus.PAUSED,
            TaskStatus.CANCELLED,
        }
    ),
    # approved -> queued (a worker claims it again); rejected, expired or revoked -> failed
    TaskStatus.AWAITING_APPROVAL: frozenset(
        {TaskStatus.QUEUED, TaskStatus.FAILED, TaskStatus.CANCELLED}
    ),
    # resumed -> queued; nobody resumed it in time -> failed
    TaskStatus.PAUSED: frozenset({TaskStatus.QUEUED, TaskStatus.FAILED, TaskStatus.CANCELLED}),
    TaskStatus.RETRYING: frozenset({TaskStatus.RUNNING, TaskStatus.CANCELLED}),
    TaskStatus.COMPLETED: frozenset(),
    TaskStatus.FAILED: frozenset(),
    TaskStatus.CANCELLED: frozenset(),
}


def can_move(current: TaskStatus, new: TaskStatus) -> bool:
    return new in ALLOWED[current]


class _Strict(BaseModel):
    # Unknown fields are refused: a body can never smuggle in ``tenant_id``, ``status`` or an id.
    model_config = ConfigDict(extra="forbid", frozen=True)


# ---------------------------------------------------------------------------- requests


STEP_AGENT_FIELDS = frozenset({"agent_id", "agent_version", "agent_version_id"})


class StepCreate(_Strict):
    """One step of the task, run by the task's own agent under the task's pinned agent version.
    A step never picks an agent or a version: another agent works through a delegated child task."""

    title: Title
    input: Payload = {}

    @model_validator(mode="after")
    def _tool_call_or_proposal(self) -> Self:
        if len({"tool_call", "proposal", "model"} & self.input.keys()) > 1:
            raise ValueError("a step is a tool call, a proposal or a model step, not a mix")
        if "proposal" in self.input:
            ProposalSpec.model_validate(self.input["proposal"])  # malformed: refused up front
        if "model" in self.input:
            ModelStepSpec.model_validate(self.input["model"])
        return self

    @model_validator(mode="before")
    @classmethod
    def _no_step_identity(cls, data: Any) -> Any:
        if isinstance(data, dict) and STEP_AGENT_FIELDS & data.keys():
            raise PublicValidationError(
                "steps run under the task's agent and pinned version and cannot name another; "
                "delegate a child task to use a different agent"
            )
        return data


class TaskCreate(_Strict):
    title: Title
    description: Description = ""
    input: Payload = {}
    priority: Annotated[int, Field(ge=0, le=100)] = 50  # higher runs first
    agent_id: UUID | None = None  # with an agent the task is queued at once
    skill_id: UUID | None = None  # a PINNED skill version the agent holds
    skill_version: Annotated[int, Field(ge=1, le=1_000_000)] | None = None
    subject_ref: SubjectRef | None = None  # the memory subject (customer, task...) it works on
    conversation_id: UUID | None = None
    max_attempts: Annotated[int, Field(ge=1, le=MAX_ATTEMPTS)] = 3
    idempotency_key: IdempotencyKey | None = None
    steps: Annotated[list[StepCreate], Field(max_length=MAX_STEPS)] = []
    # PIB-1: the tools this task may use. An agent's effective permissions are its standing grants
    # INTERSECTED with this list; empty (the default) means no tool at all. Exact tool ids only.
    tool_scope: Annotated[list[ToolName], Field(max_length=MAX_TOOL_SCOPE)] = []

    @model_validator(mode="after")
    def _skill_is_pinned(self) -> Self:
        if (self.skill_id is None) != (self.skill_version is None):
            raise ValueError("skill_id and skill_version go together")
        if len(set(self.tool_scope)) != len(self.tool_scope):
            raise ValueError("tool_scope entries must be distinct")
        for position, step in enumerate(self.steps, start=1):
            for ref in step.input.get("proposal", {}).get("evidence", []):
                if ref.startswith("step:#") and not (
                    ref[6:].isdigit() and 1 <= int(ref[6:]) < position
                ):
                    raise ValueError("a proposal can cite only EARLIER steps of the same task")
        return self


class DelegateCreate(TaskCreate):
    """A child task. Delegation needs a target agent, so ``agent_id`` is required."""

    agent_id: UUID


class TaskAssign(_Strict):
    agent_id: UUID


class TaskCancel(_Strict):
    reason: Reason | None = None


# ---------------------------------------------------------------------------- stored


class Task(_Strict):
    id: UUID
    tenant_id: UUID
    title: str
    description: str
    input: dict[str, Any]
    output: dict[str, Any] | None
    status: TaskStatus
    priority: int
    agent_id: UUID | None
    agent_version: int | None = None  # the pinned agent version
    skill_id: UUID | None
    skill_version: int | None
    subject_ref: str | None
    conversation_id: UUID | None
    parent_task_id: UUID | None
    delegated_by_agent_id: UUID | None  # the agent that created this child task
    depth: int
    origin: Origin
    attempts: int
    max_attempts: int
    tool_scope: list[str]
    available_at: datetime | None  # a retrying task may not run before this
    claimed_by: str | None  # the worker holding it
    claim_expires_at: datetime | None  # when the claim lapses if the worker goes silent
    error_code: str | None
    error_message: str | None
    idempotency_key: str | None
    request_hash: str | None
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    completed_at: datetime | None


class Step(_Strict):
    id: UUID
    tenant_id: UUID
    task_id: UUID
    step_order: int
    title: str
    agent_id: UUID | None
    input: dict[str, Any]
    output: dict[str, Any] | None
    status: StepStatus
    error_code: str | None
    error_message: str | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None


class Event(_Strict):
    seq: int
    tenant_id: UUID
    task_id: UUID
    type: EventType
    agent_id: UUID | None
    actor_id: UUID | None  # the verified user that caused it
    data: dict[str, Any]
    created_at: datetime


# ---------------------------------------------------------------------------- responses


class TaskOut(_Strict):
    id: UUID
    title: str
    description: str
    input: dict[str, Any]
    output: dict[str, Any] | None
    status: TaskStatus
    priority: int
    agent_id: UUID | None
    agent_version: int | None = None  # the pinned agent version
    skill_id: UUID | None
    skill_version: int | None
    subject_ref: str | None
    conversation_id: UUID | None
    parent_task_id: UUID | None
    delegated_by_agent_id: UUID | None
    depth: int
    origin: Origin
    attempts: int
    max_attempts: int
    tool_scope: list[str]
    available_at: datetime | None
    error_code: str | None
    error_message: str | None
    idempotency_key: str | None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    completed_at: datetime | None


class StepOut(_Strict):
    id: UUID
    task_id: UUID
    step_order: int
    title: str
    agent_id: UUID | None
    input: dict[str, Any]
    output: dict[str, Any] | None
    status: StepStatus
    error_code: str | None
    error_message: str | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None


class EventOut(_Strict):
    seq: int
    task_id: UUID
    type: EventType
    agent_id: UUID | None
    data: dict[str, Any]
    created_at: datetime


class TaskContext(_Strict):
    """What a worker needs to run a task, read from the services that own it."""

    task: TaskOut
    agent: AgentVersionOut | None = None  # the PINNED agent version, never the current one
    skill: SkillVersionOut | None  # the pinned version, read from the skill service
    memory: ContextBundle | None
    knowledge: ContextPackage | None = (
        None  # bounded, attributed retrieval (documents are untrusted)
    )


# ---------------------------------------------------------------------------- approvals (PIB-5)


class ApprovalDecision(_Strict):
    """The approver must name the digest of the payload they were shown: a decision about any other
    payload is refused (AGT-T5)."""

    payload_digest: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    reason: Reason | None = None


class ControlAction(_Strict):
    """One thing a person does on the computer they took over (S7-T06)."""

    do: Literal["click", "type", "key", "scroll"]
    x: Annotated[int, Field(ge=0, le=10_000)] | None = None
    y: Annotated[int, Field(ge=0, le=10_000)] | None = None
    text: str | None = None
    key: Literal["Enter", "Tab", "Backspace"] | None = None
    direction: Literal["up", "down"] | None = None

    @model_validator(mode="after")
    def _one_thing(self) -> Self:
        needed = {"click": {"x", "y"}, "type": {"text"}, "key": {"key"}, "scroll": {"direction"}}
        given = {name for name, value in self if name != "do" and value is not None}
        if given != needed[self.do]:
            raise ValueError("exactly the fields of this action are required")
        if self.text is not None and not plain_text(self.text):
            raise ValueError("up to 1000 characters of plain text")
        return self

    def recorded(self) -> dict[str, object]:
        """For the history: never the text itself."""
        fields = self.model_dump(exclude_none=True, exclude={"text"})
        return fields if self.text is None else {**fields, "characters": len(self.text)}

    def command(self) -> dict[str, Any]:
        """What the desktop is asked to do."""
        fields = self.model_dump(exclude_none=True, exclude={"do"})
        return {"tool": f"computer.{self.do}", **fields}


class ControlOut(_Strict):
    """A task a person can pause, or has paused."""

    status: TaskStatus
    until: datetime | None  # paused: resume it before this, or it ends
    controller: UUID | None  # who holds its computer


class Approval(_Strict):
    id: UUID
    tenant_id: UUID
    task_id: UUID
    step_id: UUID | None
    agent_id: UUID
    tool_id: str
    tool_version: int
    connection_id: UUID
    payload: dict[str, Any]  # exactly what will run: what the human is shown (PI-C4)
    payload_digest: str  # tool + agent + connection + task + payload (AGT-C2)
    status: ApprovalStatus
    requested_by: UUID
    decided_by: UUID | None
    decided_at: datetime | None
    decision_reason: str | None
    consumed_at: datetime | None
    expires_at: datetime
    created_at: datetime


class ApprovalOut(_Strict):
    id: UUID
    task_id: UUID
    step_id: UUID | None
    agent_id: UUID
    tool_id: str
    tool_version: int
    connection_id: UUID
    payload: dict[str, Any]
    payload_digest: str
    status: ApprovalStatus
    requested_by: UUID
    decided_by: UUID | None
    decided_at: datetime | None
    decision_reason: str | None
    consumed_at: datetime | None
    expires_at: datetime
    created_at: datetime
