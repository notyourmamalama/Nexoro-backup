"""What staff see of a client's work (S5-T10): ids, statuses, fixed codes, counts, timings and usage
totals, never a title, input, output, message or name. The database function returns only these
fields; these models are the second fence: a field added to the SQL later cannot reach a response
unless it is added here too."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class _Row(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class AgentRow(_Row):
    id: UUID
    coordinator: bool
    lifecycle: str
    enabled: bool
    staff_stopped: bool
    created_at: datetime


class TaskRow(_Row):
    id: UUID
    agent_id: UUID | None
    status: str
    error_code: str | None
    attempts: int
    max_attempts: int
    origin: str
    depth: int
    parent_task_id: UUID | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None


class UsageRow(_Row):
    agent_id: UUID | None
    category: str
    unit: str
    quantity: Decimal


class TenantMonitor(_Row):
    agents: list[AgentRow]
    queue: dict[str, int]  # status -> number of tasks
    errors: dict[str, int]  # error code -> number of tasks
    recent: list[TaskRow]
    usage: list[UsageRow]


class StepRow(_Row):
    id: UUID
    step_order: int
    agent_id: UUID | None
    status: str
    error_code: str | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None


class EventRow(_Row):
    seq: int
    type: str
    agent_id: UUID | None
    created_at: datetime


class TaskMonitor(_Row):
    task: TaskRow
    steps: list[StepRow]
    events: list[EventRow]
