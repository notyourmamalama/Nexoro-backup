"""Customer-facing monitoring views, computed from Nexoro's own durable records (tasks, steps,
events, tool executions, approvals, evaluations). Nothing here carries a payload, a message body, a
credential or free text: ids, statuses, fixed codes, counts and timings only."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

SpanKind = Literal["task", "attempt", "step", "tool", "approval"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TraceSpan(_Strict):
    id: str  # the record's own id, or "<task id>:<n>" for an attempt
    parent_id: str | None
    kind: SpanKind
    name: str
    started_at: datetime
    ended_at: datetime | None
    duration_ms: int | None
    status: str
    error_code: str | None
    agent_id: UUID | None = None
    tool_id: str | None = None


class TaskTrace(_Strict):
    task_id: UUID
    status: str
    spans: list[TraceSpan]


class Diagnostics(_Strict):
    task_id: UUID
    status: str
    category: Literal["none", "running", "waiting_approval", "retryable", "permanent", "cancelled"]
    error_code: str | None
    attempts: int
    max_attempts: int
    failing_step_id: UUID | None
    failing_step_order: int | None
    execution_errors: dict[str, int]  # error code -> count
    approvals: dict[str, int]  # status -> count
    last_error_execution_id: UUID | None
    latest_evaluation_verdict: str | None
    latest_evaluation_score: int | None
    event_count: int


class StatusCounts(_Strict):
    status: str
    count: int


class ToolMetrics(_Strict):
    tool_id: str
    invocations: int
    succeeded: int
    failed: int
    denied: int
    average_duration_ms: int | None


class AgentMetrics(_Strict):
    agent_id: UUID
    tasks: int
    completed: int
    failed: int
    cancelled: int
    success_rate: float | None  # completed / (completed + failed)
    average_attempts: float | None
    average_duration_ms: int | None
    tool_failures: int
    evaluations: int
    average_score: float | None
    pass_rate: float | None


class ApprovalMetrics(_Strict):
    by_status: dict[str, int]
    average_wait_ms: int | None  # request to decision


class Summary(_Strict):
    window_tasks: Annotated[int, Field(ge=0)]  # how many recent tasks this view covers
    tasks_by_status: list[StatusCounts]
    failures_by_code: dict[str, int]
    retries: int
    tools: list[ToolMetrics]
    approvals: ApprovalMetrics
    agents: list[AgentMetrics]
