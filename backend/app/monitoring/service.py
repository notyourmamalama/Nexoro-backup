# ruff: noqa: E501 - the span and metric constructors are long keyword lists
"""Task history, traces, diagnostics and agent metrics for an authorized tenant principal.

Everything is derived from Nexoro's durable PostgreSQL-backed records through the existing tenant
repositories (RLS and the signed tenant context apply unchanged). OpenTelemetry is the separate,
optional, redacted live stream (``app.telemetry``); this is the customer's own view and does not
depend on any monitoring backend being installed.

shortcut: aggregates are computed in Python over the most recent ``window`` tasks (at most 200) and
the executions and approvals of that same tenant, which is exact for the window and cheap for one
tenant's recent history. Move to SQL aggregation (``GROUP BY``) if a tenant needs history beyond a
window.
"""

from collections import Counter, defaultdict
from datetime import timedelta
from uuid import UUID

from app.agents.service import MANAGE_ROLES
from app.connectors.models import Execution, ExecutionStatus
from app.connectors.repository import ConnectorRepository
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError, TenantPrincipal
from app.evaluation.models import Evaluation, Verdict
from app.evaluation.repository import EvaluationRepository
from app.execution.runner import RETRYABLE
from app.monitoring.models import (
    AgentMetrics,
    ApprovalMetrics,
    Diagnostics,
    StatusCounts,
    Summary,
    TaskTrace,
    ToolMetrics,
    TraceSpan,
)
from app.tasks.models import Approval, ApprovalStatus, EventType, Task, TaskStatus
from app.tasks.repository import TaskRepository

MAX_WINDOW = 200
_ENDS = {
    EventType.COMPLETED,
    EventType.FAILED,
    EventType.RETRYING,
    EventType.AWAITING_APPROVAL,
    EventType.PAUSED,
    EventType.CANCELLED,
}
_APPROVAL_CODES = frozenset({"approval_required", "approval_rejected", "approval_expired"})


def _ms(delta: timedelta) -> int:
    return int(delta.total_seconds() * 1000)


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 2) if values else None


def _duration(task: Task) -> int | None:
    if task.started_at is None or task.completed_at is None:
        return None
    return _ms(task.completed_at - task.started_at)


class MonitoringService:
    def __init__(
        self,
        tasks: TaskRepository,
        connectors: ConnectorRepository,
        evaluations: EvaluationRepository,
    ) -> None:
        self._tasks = tasks
        self._connectors = connectors
        self._evaluations = evaluations

    @staticmethod
    def _require_manage(principal: TenantPrincipal) -> None:
        if principal.tenant.role not in MANAGE_ROLES:
            raise PermissionDeniedError

    def _task(self, principal: TenantPrincipal, task_id: UUID) -> Task:
        task = self._tasks.get_task(principal, task_id)
        if task is None:
            raise TenantNotFoundError
        return task

    # ------------------------------------------------------------------ trace

    def trace(self, principal: TenantPrincipal, task_id: UUID) -> TaskTrace:
        """The task, its attempts, steps, tool calls and approvals as one ordered, nested timeline."""
        self._require_manage(principal)
        task = self._task(principal, task_id)
        root = str(task.id)
        spans = [
            TraceSpan(
                id=root, parent_id=None, kind="task", name="task", started_at=task.created_at,
                ended_at=task.completed_at, duration_ms=_duration(task), status=task.status.value,
                error_code=task.error_code, agent_id=task.agent_id,
            )
        ]  # fmt: skip
        events = self._tasks.list_events(principal, task_id, after_seq=0, limit=200)
        open_attempt: tuple[str, object, int] | None = None
        n = 0
        for event in events:
            if event.type is EventType.STARTED:
                n += 1
                open_attempt = (f"{root}:{n}", event.created_at, n)
            elif event.type in _ENDS and open_attempt is not None:
                attempt_id, started, _ = open_attempt
                spans.append(
                    TraceSpan(
                        id=attempt_id, parent_id=root, kind="attempt", name=f"attempt {n}",
                        started_at=started,
                        ended_at=event.created_at,
                        duration_ms=_ms(event.created_at - started),  # type: ignore[operator]
                        status=event.type.value.removeprefix("task."),
                        error_code=event.data.get("error_code"), agent_id=event.agent_id,
                    )
                )  # fmt: skip
                open_attempt = None
        for step in self._tasks.list_steps(principal, task_id):
            if step.started_at is None:
                continue
            spans.append(
                TraceSpan(
                    id=str(step.id), parent_id=root, kind="step", name=f"step {step.step_order}",
                    started_at=step.started_at, ended_at=step.completed_at,
                    duration_ms=_ms(step.completed_at - step.started_at) if step.completed_at else None,
                    status=step.status.value, error_code=step.error_code, agent_id=step.agent_id,
                )
            )  # fmt: skip
        for run in self._executions(principal, task_id):
            spans.append(
                TraceSpan(
                    id=str(run.id), parent_id=root, kind="tool", name=run.tool_id,
                    started_at=run.created_at - timedelta(milliseconds=run.duration_ms),
                    ended_at=run.created_at, duration_ms=run.duration_ms, status=run.status.value,
                    error_code=run.error_code, agent_id=run.agent_id, tool_id=run.tool_id,
                )
            )  # fmt: skip
        for approval in self._tasks.list_approvals(
            principal, status=None, task_id=task_id, limit=200
        ):
            ended = approval.decided_at
            spans.append(
                TraceSpan(
                    id=str(approval.id), parent_id=str(approval.step_id or task.id), kind="approval",
                    name=f"approval {approval.tool_id}", started_at=approval.created_at,
                    ended_at=ended,
                    duration_ms=_ms(ended - approval.created_at) if ended else None,
                    status=approval.status.value, error_code=None, agent_id=approval.agent_id,
                    tool_id=approval.tool_id,
                )
            )  # fmt: skip
        spans.sort(
            key=lambda s: (s.kind != "task", s.started_at, s.id)
        )  # the task first, then by time
        return TaskTrace(task_id=task_id, status=task.status.value, spans=spans)

    def _executions(self, principal: TenantPrincipal, task_id: UUID) -> list[Execution]:
        runs = self._connectors.list_executions(
            principal, tool_id=None, agent_id=None, task_id=task_id, connection_id=None, limit=200
        )
        return sorted(runs, key=lambda r: r.created_at)

    # ------------------------------------------------------------------ diagnostics

    def diagnostics(self, principal: TenantPrincipal, task_id: UUID) -> Diagnostics:
        """Why a task ended as it did, in fixed codes and counts."""
        self._require_manage(principal)
        task = self._task(principal, task_id)
        steps = self._tasks.list_steps(principal, task_id)
        runs = self._executions(principal, task_id)
        approvals = self._tasks.list_approvals(principal, status=None, task_id=task_id, limit=200)
        evaluations = self._evaluations.list(
            principal, task_id=task_id, agent_id=None, verdict=None, limit=1
        )
        failed_step = next((s for s in steps if s.status.value == "failed"), None)
        errors = Counter(
            r.error_code for r in runs if r.error_code and r.error_code not in _APPROVAL_CODES
        )
        last_error = next((r for r in reversed(runs) if r.status is ExecutionStatus.FAILED), None)
        return Diagnostics(
            task_id=task_id,
            status=task.status.value,
            category=self._category(task),
            error_code=task.error_code,
            attempts=task.attempts,
            max_attempts=task.max_attempts,
            failing_step_id=failed_step.id if failed_step else None,
            failing_step_order=failed_step.step_order if failed_step else None,
            execution_errors=dict(errors),
            approvals=dict(Counter(a.status.value for a in approvals)),
            last_error_execution_id=last_error.id if last_error else None,
            latest_evaluation_verdict=evaluations[0].verdict.value if evaluations else None,
            latest_evaluation_score=evaluations[0].score if evaluations else None,
            event_count=len(self._tasks.list_events(principal, task_id, after_seq=0, limit=200)),
        )

    @staticmethod
    def _category(task: Task) -> str:
        if task.status in (TaskStatus.COMPLETED, TaskStatus.PENDING, TaskStatus.QUEUED):
            return "none" if task.status is TaskStatus.COMPLETED else "running"
        if task.status in (TaskStatus.RUNNING, TaskStatus.PAUSED):
            return "running"
        if task.status is TaskStatus.AWAITING_APPROVAL:
            return "waiting_approval"
        if task.status is TaskStatus.CANCELLED:
            return "cancelled"
        if task.status is TaskStatus.RETRYING or task.error_code in RETRYABLE:
            return "retryable"
        return "permanent"

    # ------------------------------------------------------------------ summary

    def summary(self, principal: TenantPrincipal, window: int = 100) -> Summary:
        self._require_manage(principal)
        tasks = self._tasks.list_tasks(
            principal,
            status=None,
            agent_id=None,
            parent_task_id=None,
            limit=min(window, MAX_WINDOW),
        )
        ids = {t.id for t in tasks}
        runs = [
            r
            for r in self._connectors.list_executions(
                principal,
                tool_id=None,
                agent_id=None,
                task_id=None,
                connection_id=None,
                limit=MAX_WINDOW,
            )
            if r.task_id in ids
        ]
        approvals = [
            a
            for a in self._tasks.list_approvals(
                principal, status=None, task_id=None, limit=MAX_WINDOW
            )
            if a.task_id in ids
        ]
        scores = self._evaluations.list(
            principal, task_id=None, agent_id=None, verdict=None, limit=MAX_WINDOW
        )
        return Summary(
            window_tasks=len(tasks),
            tasks_by_status=[
                StatusCounts(status=s, count=n)
                for s, n in sorted(Counter(t.status.value for t in tasks).items())
            ],
            failures_by_code=dict(
                Counter(
                    t.error_code for t in tasks if t.status is TaskStatus.FAILED and t.error_code
                )
            ),
            retries=sum(max(t.attempts - 1, 0) for t in tasks)
            + sum(t.status is TaskStatus.RETRYING for t in tasks),  # plus retries already scheduled
            tools=self._tools(runs),
            approvals=self._approvals(approvals),
            agents=self._agents(tasks, runs, [e for e in scores if e.task_id in ids]),
        )

    @staticmethod
    def _tools(runs: list[Execution]) -> list[ToolMetrics]:
        by_tool: dict[str, list[Execution]] = defaultdict(list)
        for r in runs:
            by_tool[r.tool_id].append(r)
        out = []
        for tool, items in sorted(by_tool.items()):
            counted = [r for r in items if r.status is not ExecutionStatus.DENIED]
            out.append(
                ToolMetrics(
                    tool_id=tool,
                    invocations=len(items),
                    succeeded=sum(r.status is ExecutionStatus.SUCCEEDED for r in items),
                    failed=sum(r.status is ExecutionStatus.FAILED for r in items),
                    denied=sum(r.status is ExecutionStatus.DENIED for r in items),
                    average_duration_ms=int(m)
                    if (m := _mean([r.duration_ms for r in counted])) is not None
                    else None,
                )
            )
        return out

    @staticmethod
    def _approvals(approvals: list[Approval]) -> ApprovalMetrics:
        waits = [
            _ms(a.decided_at - a.created_at)
            for a in approvals
            if a.decided_at is not None and a.status is not ApprovalStatus.PENDING
        ]
        mean = _mean([float(w) for w in waits])
        return ApprovalMetrics(
            by_status=dict(Counter(a.status.value for a in approvals)),
            average_wait_ms=int(mean) if mean is not None else None,
        )

    @staticmethod
    def _agents(
        tasks: list[Task], runs: list[Execution], evaluations: list[Evaluation]
    ) -> list[AgentMetrics]:
        by_agent: dict[UUID, list[Task]] = defaultdict(list)
        for t in tasks:
            if t.agent_id is not None:
                by_agent[t.agent_id].append(t)
        out = []
        for agent, items in sorted(by_agent.items(), key=lambda kv: str(kv[0])):
            done = [t for t in items if t.status is TaskStatus.COMPLETED]
            failed = [t for t in items if t.status is TaskStatus.FAILED]
            mine = [e for e in evaluations if e.agent_id == agent]
            durations = [d for t in done if (d := _duration(t)) is not None]
            mean_duration = _mean([float(d) for d in durations])
            out.append(
                AgentMetrics(
                    agent_id=agent,
                    tasks=len(items),
                    completed=len(done),
                    failed=len(failed),
                    cancelled=sum(t.status is TaskStatus.CANCELLED for t in items),
                    success_rate=round(len(done) / (len(done) + len(failed)), 4)
                    if done or failed
                    else None,
                    average_attempts=_mean([float(t.attempts) for t in items if t.attempts]),
                    average_duration_ms=int(mean_duration) if mean_duration is not None else None,
                    tool_failures=sum(
                        r.agent_id == agent and r.status is ExecutionStatus.FAILED for r in runs
                    ),
                    evaluations=len(mine),
                    average_score=_mean([float(e.score) for e in mine]),
                    pass_rate=round(sum(e.verdict is Verdict.PASS for e in mine) / len(mine), 4)
                    if mine
                    else None,
                )
            )
        return out
