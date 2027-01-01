"""The first end-to-end execution path: claim a task, run its steps through the ToolExecutor, record
the results. A step is a declared tool call, a proposal or, when a ``ModelProvider`` is wired in, a
bounded model step whose tool calls take the same sandboxed ToolExecutor path as a scripted one.

Identity (the honest limit). ``run_once`` acts as ONE verified ``TenantPrincipal``, the same signed
tenant context every other repository uses, so row-level security isolates the tenant exactly as for
an API call, and it can only see that tenant's tasks. There is NO worker identity that spans
tenants and none is created here: an unattended dispatcher that polls every tenant needs a decision
the current design (DECISIONS S3b) does not make, namely which database principal may enumerate
tenants with queued work and how it then obtains a per-tenant signed context. Until then, a
verified owner or member (or a future, separately approved service principal for ONE tenant) calls
``run_once`` for their tenant.

Rules this module relies on, all enforced below it:
- ``TaskService.claim`` picks the task atomically (``SKIP LOCKED`` in PostgreSQL) and returns the
  claim's ``attempt``; every later write (steps, result) is fenced by ``attempt`` and ``worker``, so
  a worker that was cancelled, timed out or replaced gets a ``ConflictError`` and writes nothing.
  This module treats that as "stop quietly", never as something to retry or work around.
- Tools run ONLY through ``ToolExecutor.invoke`` (standing grant, skill, OAuth scopes, task scope):
  nothing here opens a credential or calls a provider.
- A step's tool call is data in ``step.input["tool_call"]``; nothing in a task or skill is executed.
"""

import base64
import hashlib
import json
import logging
import re
from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, ValidationError

from app import telemetry
from app.connectors.browser import BROWSER_REFUSALS
from app.connectors.computer import ACTIONS, SCREENSHOT
from app.connectors.executor import JOURNALED_TOOLS, ToolExecutor
from app.connectors.models import ExecutionStatus, ToolId
from app.continuity.models import ProposalSpec
from app.continuity.service import AgentStateService, HandoverService, ProposalRejectedError
from app.core.security.contracts import (
    PermissionDeniedError,
    TenantNotFoundError,
    TenantPrincipal,
)
from app.core.security.infrastructure import (
    InfrastructureReason,
    InfrastructureUnavailableError,
)
from app.execution import untrusted
from app.execution.conversation import ConversationRecorder
from app.execution.delegation import (
    DELEGATE_SPEC,
    DELEGATE_TOOL,
    MAX_GOAL_CHARS,
    PLAN_SPEC,
    PLAN_TOOL,
    TEAM_TASK_RULE,
    TERMINAL,
    WORKFORCE_SPEC,
    WORKFORCE_TOOL,
    ChildResult,
    DelegateRequest,
    DelegationPolicy,
    PlanRequest,
    check_plan,
    clean_args,
    clean_plan,
    completeness,
    completion_note,
    goal_context,
    incomplete_message,
    refusal_text,
    roster_text,
    synthesis_prompt,
)
from app.execution.escalation import (
    ESCALATION_SPEC,
    ESCALATION_TOOL,
    NEXT_TIER,
    EscalationPolicy,
    EscalationRequest,
    child_input,
)
from app.execution.lease import (
    DEFAULT_HEARTBEAT_SECONDS,
    DEFAULT_LEASE_SECONDS,
    MAX_LEASE_SECONDS,
    LeaseHeartbeat,
    validate_timing,
)
from app.files.context import RULE as DOCUMENT_RULE
from app.files.context import DocumentServices
from app.files.report import (
    REPORT_SPEC,
    REPORT_TOOL,
    ReportError,
    ReportSpec,
    render_pdf,
    report_filename,
)
from app.files.review import review as review_findings
from app.files.validate import UploadRefusedError
from app.knowledge.retrieval import given_documents
from app.llm.contracts import (
    MAX_OUTPUT_TOKENS,
    MAX_TURNS,
    TIER_RANK,
    Image,
    ModelError,
    ModelProvider,
    ModelRequest,
    ModelResponse,
    ModelStepSpec,
    Tier,
    ToolSpec,
    ToolUse,
    Turn,
)
from app.llm.prompt import build_system
from app.memory.repository import ClaimFence, StaleClaimError
from app.sandbox.context import LimitError, SandboxConfigurationError, SandboxViolation
from app.sandbox.desktop import NOT_ENABLED, DesktopError
from app.sandbox.egress import EgressPolicyError
from app.sandbox.isolation import IsolationUnavailableError
from app.sandbox.service import SandboxManager, SandboxOpenError, SandboxSession
from app.skills.errors import ConflictError
from app.tasks.evidence import Evidence, describe
from app.tasks.models import (
    MAX_DEPTH,
    MAX_PAYLOAD_BYTES,
    DelegateCreate,
    Step,
    StepCreate,
    StepStatus,
    Task,
    TaskCancel,
    TaskContext,
    TaskCreate,
    TaskStatus,
)
from app.tasks.repository import EXECUTION_STOPPED
from app.tasks.service import TaskService
from app.usage.budgets import BudgetDenied, BudgetScope, ReservationRequest, ReservationStatus
from app.usage.models import Category, UsageFilter
from app.usage.service import UsageService, record_quietly

logger = logging.getLogger("nexoro.evidence")

# the heartbeat of the task currently running on this thread (None outside run_once)
_BEAT: ContextVar[LeaseHeartbeat | None] = ContextVar("nexoro_lease_beat", default=None)
# Refusals a model may correct (it is told the fixed code); every other refusal ends the step.
SCREEN_REFUSALS = (
    "screenshot_required",
    "outside_screen",
    "screen_changed",
    "already_acted",
    "action_limit",
)
CORRECTABLE = frozenset({"invalid_input", *SCREEN_REFUSALS, *BROWSER_REFUSALS})
RESERVATION_TTL = (
    900  # longer than any gateway chain of provider calls: a hold must outlive its call
)
PAUSED_NOTE = (
    "A person paused you here and may have used the computer meanwhile. What is on the screen may "
    "have changed: look at it again before you act. Then go on with the task."
)
NOT_DONE = "not done: a person paused you before this action"
NOT_YET = (
    "not done: an action before it had to wait for approval. Ask again if it still fits the screen"
)
NO_PICTURE = "no picture: take a screenshot before the next action"
MAX_TOOL_RESULT_CHARS = 20_000  # what one tool result may add to the model's context
# Provider conditions that may pass by themselves. Everything else (a denial, a bad input, a
# credential problem, a forbidden call) would fail the same way again, so it ends the task.
RETRYABLE = frozenset({"provider_unavailable", "rate_limited"})


class ToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    tool_id: ToolId
    connection_id: UUID
    skill_id: UUID
    input: dict[str, Any] = {}


@dataclass(frozen=True)
class RunReport:
    # idle, completed, failed, retrying, awaiting_approval, paused, lost_claim, stopped
    outcome: str
    task_id: UUID | None = None
    attempt: int | None = None
    steps_run: int = 0
    error_code: str | None = None
    duration_ms: int | None = None  # started to finished, by the store's clock, when it ended
    context: TaskContext | None = None  # the agent's pinned skill and memory, as loaded for the run


PLAN_UNEXECUTED = "plan_without_delegation"


def _proposal_output(status: str, **fields: str) -> dict[str, Any]:
    return {
        "proposal": {
            "status": status,
            "verification": "unverified",
            "provenance": "caller_supplied",
            **fields,
        }
    }


class _StopError(Exception):
    """The step failed: end the attempt with this code."""

    def __init__(self, code: str, retryable: bool = False, detail: str | None = None) -> None:
        self.detail = detail  # safe, structured context stored as the error message
        super().__init__(code)
        self.code = code
        self.retryable = retryable


class _TenantStoppedError(Exception):
    """Staff suspended the workspace (``tenant_suspended``) or stopped this task's agent
    (``agent_stopped``). The task already ended with that code (a deliberate stop, not a failure to
    retry); this worker writes nothing more."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _PausedError(Exception):
    """The task was paused before its next action, nothing ran: that action needs a human approval,
    or a person asked for a pause (``paused``)."""

    def __init__(self, outcome: str = "awaiting_approval") -> None:
        super().__init__(outcome)
        self.outcome = outcome


@dataclass(frozen=True)
class _Kept:
    """A model step in the middle, kept with the machine while a person has paused it (S7-T07) or an
    action on its screen waits for approval (S7-T04), so that it goes on instead of starting again.
    In this process's memory only."""

    step: UUID
    turn_no: int
    turns: tuple[Turn, ...]
    calls: list[dict[str, Any]]
    denied: list[str]
    seen: dict[tuple[str, str], int]
    plan: dict[str, Any] | None
    started: list[dict[str, Any]]
    planned_now: bool
    corrections: int
    last: ModelResponse | None
    acted: int  # approved screen actions this conversation has done
    waiting: ToolUse | None = None  # the action that waits for approval
    unasked: tuple[Turn, ...] = ()  # what the rest of that answer is told


def _millis(task: Task) -> int | None:
    if task.started_at is None or task.completed_at is None:
        return None
    return int((task.completed_at - task.started_at).total_seconds() * 1000)


class TaskRunner:
    def __init__(
        self,
        tasks: TaskService,
        executor: ToolExecutor,
        sandbox: SandboxManager,
        handovers: HandoverService | None = None,
        state: AgentStateService | None = None,
        usage: UsageService | None = None,
        *,
        production: bool = False,
        model: ModelProvider | None = None,
        escalation: EscalationPolicy | None = None,
        conversations: ConversationRecorder | None = None,
        token_budget: int | None = None,
        platform_token_limit: int | None = None,
        delegation: DelegationPolicy | None = None,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        heartbeat_seconds: float = DEFAULT_HEARTBEAT_SECONDS,
        documents: DocumentServices | None = None,
        evidence: Evidence | None = None,
    ) -> None:
        """A runner cannot exist without a sandbox: there is no optional path. With ``production``
        the boundary is also checked for production grade (see ``SandboxManager.assert_ready``);
        only ``app.execution.production.build_production_runner`` sets it, and it is re-checked on
        every ``run_once`` so a boundary that was disabled or replaced later stops all execution."""
        if not isinstance(sandbox, SandboxManager):
            raise SandboxConfigurationError("sandbox_required")
        sandbox.assert_ready(executor, production=production)
        validate_timing(lease_seconds, heartbeat_seconds)
        self._lease = lease_seconds
        self._heartbeat = heartbeat_seconds
        self._production = production
        if (escalation is not None or token_budget is not None) and usage is None:
            raise ValueError("a token budget needs usage accounting to enforce it")
        if token_budget is not None and token_budget < 1:
            raise ValueError("the token budget must be positive")
        self._token_budget = token_budget
        if platform_token_limit is not None and (usage is None or platform_token_limit < 1):
            raise ValueError("a platform token limit needs usage accounting and must be positive")
        self._platform_limit = platform_token_limit
        self._model = model
        self._escalation = escalation
        self._conversations = conversations
        self._delegation = delegation
        self._documents = documents
        self._evidence = evidence
        self._sandbox = sandbox
        self._usage = usage
        self._state = state
        self._tasks = tasks
        self._executor = executor
        self._handovers = handovers

    def sweep(self, principal: TenantPrincipal) -> int:
        """Crash recovery that needs no new claim: settle lapsed leases, then destroy the sandboxes
        and close the records of executions whose task attempt is no longer the live one (their
        worker died). When a task's state cannot be read its execution is left alone: it is only
        ever destroyed on proof."""
        self._tasks.settle_expired(principal)

        def live(task_id: UUID, attempt: int) -> bool:
            try:
                task = self._tasks.get(principal, task_id)
            except Exception:  # noqa: BLE001 - unsure means live
                return True
            return task.status is TaskStatus.RUNNING and task.attempts == attempt

        def waiting(task_id: UUID) -> bool:
            try:
                task = self._tasks.get(principal, task_id)
                if self._tasks.stop_reason(principal, task.agent_id):
                    return False  # staff stopped the agent, the tenant or everything
            except Exception:  # noqa: BLE001 - unsure means keep; its deadline still applies
                return True
            return task.status in (
                TaskStatus.AWAITING_APPROVAL, TaskStatus.PAUSED, TaskStatus.QUEUED
            )  # fmt: skip

        self._sandbox.release_parked(principal, waiting)
        return self._sandbox.recover_orphans(principal, live)

    def end_due(self) -> int:
        """Delete the machines whose task was stopped or whose time is over (S7-T08). The worker
        calls this every few seconds from its own thread, also while it works for another client."""

        def stopped(principal: TenantPrincipal, task_id: UUID) -> bool:
            try:
                task = self._tasks.get(principal, task_id)
                if task.status in TERMINAL:
                    return True
                return self._tasks.stop_reason(principal, task.agent_id) is not None
            except InfrastructureUnavailableError as error:  # an outage proves nothing
                return error.reason is InfrastructureReason.PRINCIPAL_REJECTED  # client suspended
            except Exception:  # noqa: BLE001 - unsure: the session's time limit still applies
                return False

        return self._sandbox.end_due(stopped)

    def drop_tenant(self, tenant_id: UUID) -> int:
        return self._sandbox.drop_tenant(tenant_id)

    def run_once(
        self,
        principal: TenantPrincipal,
        worker: str,
        lease_seconds: int | None = None,
    ) -> RunReport:
        """Claim the next eligible task of this tenant and run it to its next resting state. The
        claim is a lease the runner renews (a heartbeat thread) for as long as the work runs."""
        lease = self._lease if lease_seconds is None else lease_seconds
        heartbeat = min(self._heartbeat, lease / 3)
        if self._tasks.stop_reason(principal):
            return RunReport("idle")  # staff stopped all execution or this tenant (S5-T11)
        # Fail closed BEFORE claiming: a broken boundary must not claim (and so fail) any task.
        self._sandbox.assert_ready(self._executor, production=self._production)
        self._synthesize(principal)  # a finished delegation gets its consolidation task
        task = self._tasks.claim(principal, worker, lease)
        if task is None:
            return RunReport("idle")
        with telemetry.span(
            "nexoro.task.run",
            tenant_id=principal.tenant.tenant_id,
            task_id=task.id,
            agent_id=task.agent_id,
            attempt=task.attempts,
            worker=worker,
        ) as sp:
            with LeaseHeartbeat(
                lambda: self._tasks.renew_lease(
                    principal, task.id, attempt=task.attempts, worker=worker, lease_seconds=lease
                ),
                lease,
                heartbeat,
            ) as beat:
                token = _BEAT.set(beat)
                try:
                    report = self._run_claimed(principal, task, worker)
                finally:
                    _BEAT.reset(token)
            sp.set("outcome", report.outcome)
            if report.error_code is not None:
                sp.set("error_code", report.error_code)
            if report.outcome in ("failed", "retrying"):
                sp.error(report.error_code or report.outcome)
            self._record(report)
            return report

    @staticmethod
    def _record(report: RunReport) -> None:
        telemetry.count(
            "nexoro.tasks.finished", outcome=report.outcome, error_code=report.error_code
        )
        if report.outcome == "retrying":
            telemetry.count("nexoro.tasks.retries", error_code=report.error_code)
        if report.duration_ms is not None:
            telemetry.observe("nexoro.task.duration_ms", report.duration_ms, outcome=report.outcome)
        telemetry.log(
            "task.run.finished",
            task_id=report.task_id,
            attempt=report.attempt,
            outcome=report.outcome,
            error_code=report.error_code,
        )

    def _run_claimed(
        self,
        principal: TenantPrincipal,
        task: Task,
        worker: str,
    ) -> RunReport:
        """Run the claimed attempt. The SandboxManager owns the whole sandbox lifecycle (open with
        the live claim, run, always close); this only supplies the body. If the sandbox cannot be
        opened the attempt fails closed: nothing runs outside the boundary."""
        try:
            held = self._sandbox.held_session(principal, task)
            lost = held is None and self._tasks.was_resumed(principal, task.id)
            if self._executor.revoke_lost_sessions(principal, task.id, held) or lost:
                return self._end(principal, task, worker, "computer_session_lost", False, 0, None)
            return self._sandbox.run(
                principal,
                task,
                worker,
                # the heartbeat renews the claim, so the sandbox's own wall limit is the bound (it
                # used to be 90 percent of one lease, which cut long work short)
                MAX_LEASE_SECONDS,
                lambda session: self._run_steps(principal, task, worker, session),
                lambda report: (report.outcome, report.error_code),
            )
        except SandboxOpenError as failed:
            cause = failed.cause
            if isinstance(cause, StaleClaimError):
                return RunReport("lost_claim", task.id, task.attempts, 0)
            if isinstance(
                cause, EgressPolicyError
            ):  # an unreadable policy opens nothing; retry is futile
                return self._end(principal, task, worker, cause.code, False, 0, None)
            if isinstance(cause, IsolationUnavailableError):  # never run on a weaker boundary
                return self._end(principal, task, worker, "isolation_unavailable", True, 0, None)
            if isinstance(cause, DesktopError):  # normally the claim waits; this is the lost race
                again = cause.code != NOT_ENABLED
                return self._end(principal, task, worker, cause.code, again, 0, None)
            if isinstance(cause, TenantNotFoundError):
                return self._end(principal, task, worker, "invalid_reference", False, 0, None)
            if isinstance(cause, SandboxConfigurationError):
                return self._end(principal, task, worker, "sandbox_misconfigured", False, 0, None)
            if isinstance(cause, SandboxViolation | ConflictError):
                return self._end(principal, task, worker, "sandbox_refused", False, 0, None)
            if isinstance(cause, InfrastructureUnavailableError | PermissionDeniedError):
                return self._end(principal, task, worker, "sandbox_unavailable", True, 0, None)
            # a provisioning or any other failure: fail closed, never run outside the boundary
            return self._end(principal, task, worker, "sandbox_unavailable", True, 0, None)

    def _run_steps(
        self, principal: TenantPrincipal, task: Task, worker: str, session: SandboxSession
    ) -> RunReport:
        session.require_active()  # a runtime check: steps only ever run inside a live sandbox
        attempt = task.attempts
        # one attempt, fenced on this claim: a stale worker cannot record it, a repeat is a no-op
        extra = {"sandbox_id": str(session.id), "isolation": session.isolation}
        record_quietly(self._usage, "record_task_attempt", principal, task, worker, extra)
        record_quietly(self._usage, "recover_abandoned", principal)  # reservations of dead workers
        try:
            with telemetry.span(
                "nexoro.task.resolve", task_id=task.id, agent_id=task.agent_id
            ) as rs:
                context = self._tasks.resolve(principal, task.id)  # pinned skill, memory, scope
                if context.skill is not None:
                    rs.set("skill_id", context.skill.skill_id)
                    rs.set("skill_version", context.skill.version)
        except TenantNotFoundError:
            return self._end(principal, task, worker, "invalid_reference", False, 0, None)
        run = 0
        try:
            for step in self._tasks.steps(principal, task.id):
                if step.status is StepStatus.COMPLETED:
                    continue  # a retry resumes after what already finished
                self._still_mine()
                self._halt_if_stopped(principal, task, worker)
                self._pause_if_asked(principal, task, worker, session)
                try:
                    session.begin_step()  # the deadline and the step budget, before any work
                except LimitError as limit:
                    raise _StopError(
                        limit.code, retryable=limit.code == "sandbox_timeout"
                    ) from None
                except SandboxViolation:
                    raise _StopError("sandbox_violation") from None
                self._run_step(principal, task, step, worker, session, context)
                run += 1
            self._still_mine()
            finished = self._tasks.steps(principal, task.id)
            if not finished:
                raise _StopError("no_steps")  # nothing to execute is not a success
            # A coordinator that planned but delegated nothing has made no completeness claim and
            # no work exists: flag it, so the sweep gives the plan its reassessment.
            unexecuted = any(
                s.output and s.output.get("plan_created") and not s.output.get("delegation")
                for s in finished
            )
            done = self._tasks.complete(
                principal,
                task.id,
                attempt=attempt,
                worker=worker,
                output={
                    "steps_run": run,
                    **({"coordination": PLAN_UNEXECUTED} if unexecuted else {}),
                },
            )
        except ConflictError:  # cancelled, expired or taken over: this worker may write nothing
            if code := self._stop_code(principal, task):  # ...if staff stopped it, that is why
                return self._stopped_report(principal, task, worker, attempt, run, code, context)
            return RunReport("lost_claim", task.id, attempt, run, context=context)
        except InfrastructureUnavailableError:
            if code := self._stop_code(principal, task):  # a suspended tenant's context is refused
                return self._stopped_report(principal, task, worker, attempt, run, code, context)
            raise
        except _PausedError as paused:
            return RunReport(paused.outcome, task.id, attempt, run, context=context)
        except _TenantStoppedError as stopped:
            return self._stopped_report(
                principal, task, worker, attempt, run, stopped.code, context
            )
        except _StopError as stop:
            return self._end(
                principal, task, worker, stop.code, stop.retryable, run, context, stop.detail
            )
        return RunReport(
            "completed", done.id, attempt, run, duration_ms=_millis(done), context=context
        )

    # ------------------------------------------------------------------ one step

    def _run_step(
        self,
        principal: TenantPrincipal,
        task: Task,
        step: Step,
        worker: str,
        session: SandboxSession,
        context: TaskContext,
    ) -> None:
        with telemetry.span(
            "nexoro.step.run",
            tenant_id=principal.tenant.tenant_id,
            task_id=task.id,
            step_id=step.id,
            step_order=step.step_order,
            agent_id=task.agent_id,
        ) as sp:
            self._run_step_inner(principal, task, step, worker, sp, session, context)

    def _run_step_inner(
        self,
        principal: TenantPrincipal,
        task: Task,
        step: Step,
        worker: str,
        sp: Any,
        session: SandboxSession,
        context: TaskContext,
    ) -> None:
        attempt = task.attempts
        self._tasks.start_step(principal, task.id, step.id, attempt=attempt, worker=worker)
        try:
            output = self._execute(principal, task, step, worker, session, context)
            if "model" in step.input and (given := given_documents(context.knowledge)):
                known = {**output, "used_documents": given}  # shown under the answer
                if len(json.dumps(known)) <= MAX_PAYLOAD_BYTES:
                    output = known
            self._still_mine()  # a result is recorded only while this worker still holds the claim
            self._record_reply(principal, task, step, output)
        except _PausedError:
            sp.set("outcome", "paused")  # PIB-5: nothing ran
            telemetry.count("nexoro.steps.finished", outcome="paused")
            raise
        except _StopError as error:
            stop = error
            self._still_mine()
            if session.context.cut:  # its machine was deleted: say why, not what broke
                self._halt_if_stopped(principal, task, worker)
                if not session.context.seconds_left():
                    stop = _StopError("session_time_limit")
            sp.set("outcome", "failed")
            sp.error(stop.code)
            telemetry.count("nexoro.steps.finished", outcome="failed", error_code=stop.code)
            self._tasks.fail_step(
                principal,
                task.id,
                step.id,
                attempt=attempt,
                worker=worker,
                error_code=stop.code,
                error_message=stop.detail or "step failed",
            )
            raise stop from None
        finished = self._tasks.complete_step(
            principal, task.id, step.id, attempt=attempt, worker=worker, output=output
        )
        sp.set("outcome", "completed")
        telemetry.count("nexoro.steps.finished", outcome="completed")
        if finished.started_at is not None and finished.completed_at is not None:
            took = (finished.completed_at - finished.started_at).total_seconds() * 1000
            telemetry.observe("nexoro.step.duration_ms", took, outcome="completed")

    def _halt_if_stopped(self, principal: TenantPrincipal, task: Task, worker: str) -> None:
        """The tenant stop (S5-T11), asked of the database before every step, model turn and tool
        call, not only at the claim. The database has already ended the task as ``tenant_suspended``
        (and refuses every tenant write), so the worker only stops and writes nothing more. A
        provider call already sent is not recalled; an interrupted step is not retried by itself."""
        if code := self._stop_code(principal, task, quiet=False):
            raise _TenantStoppedError(code)

    def _pause_if_asked(
        self,
        principal: TenantPrincipal,
        task: Task,
        worker: str,
        session: SandboxSession,
        keep: Callable[[], _Kept] | None = None,
    ) -> None:
        """A person asked for a pause (S7-T07): between two actions, give the claim up and let the
        manager keep the machine, with what the step needs to go on. The worker is then free."""
        context = session.context
        if context.pausing is None:
            return
        self._still_mine()
        self._tasks.pause_claimed(
            principal, task.id, attempt=task.attempts, worker=worker, by=context.pausing,
            seconds=max(1, round(min(self._sandbox.park_seconds, context.seconds_left()))),
        )  # fmt: skip
        context.kept = keep() if keep is not None else None
        raise _PausedError("paused")

    def _stop_code(
        self, principal: TenantPrincipal, task: Task, *, quiet: bool = True
    ) -> str | None:
        """Why staff stopped this task: all execution first, then the tenant, then its agent
        (S5-T11, precedence in ``TaskService.stop_reason``). ``quiet`` turns a failed check into
        "not stopped" for the
        error paths, where the caller's own handling applies."""
        try:
            return self._tasks.stop_reason(principal, task.agent_id)
        except Exception:
            if not quiet:
                raise
        return None

    def _stopped_report(
        self,
        principal: TenantPrincipal,
        task: Task,
        worker: str,
        attempt: int,
        run: int,
        code: str,
        context: TaskContext | None,
    ) -> RunReport:
        """The stop outcome. A tenant or agent stop was already written by the database function.
        Stopping ALL execution writes nothing for every workspace at once, so this worker ends the
        task it holds, for good (never retried), with its own code, by the fenced write.
        If the claim is already gone, lease expiry settles it with the same code."""
        if code == EXECUTION_STOPPED:
            try:
                self._tasks.fail(
                    principal,
                    task.id,
                    attempt=attempt,
                    worker=worker,
                    error_code=code,
                    error_message="stopped: all execution was stopped by Nexoro staff",
                    retryable=False,
                )
            except (ConflictError, InfrastructureUnavailableError, TenantNotFoundError):
                pass
        return RunReport("stopped", task.id, attempt, run, code, context=context)

    @staticmethod
    def _still_mine() -> None:
        """Raise ConflictError (the existing lost-claim path) once the heartbeat knows the lease is
        gone. The database fence refuses a stale write regardless; this stops it being attempted."""
        if (beat := _BEAT.get()) is not None:
            beat.require()

    def _record_reply(
        self, principal: TenantPrincipal, task: Task, step: Step, output: dict[str, Any]
    ) -> None:
        """A conversation's answer is stored BEFORE the step completes, so it can never be lost to a
        crash between the two. It is idempotent per (task, step): a retry stores nothing twice. A
        handover to a stronger worker (an escalation) is not an answer; the child answers."""
        text = output.get("text")
        if (
            self._conversations is None
            or task.conversation_id is None
            or "model" not in step.input
            or not isinstance(text, str)
            or not text.strip()
            or "escalation" in output
        ):
            return
        try:
            self._conversations.record_reply(principal, task, step.id, text)
        except StaleClaimError:
            raise  # this worker lost the task: it writes nothing and the attempt ends as lost_claim
        except (InfrastructureUnavailableError, PermissionDeniedError):
            raise _StopError("conversation_unavailable", retryable=True) from None
        except (ConflictError, TenantNotFoundError):
            raise _StopError("conversation_refused") from None

    def _propose(
        self, principal: TenantPrincipal, task: Task, step: Step, worker: str
    ) -> dict[str, Any]:
        """A proposal step: the task offers a decision or a learning for later tasks. It is OPTIONAL
        work: a refused or unstorable proposal is recorded in the step output and the task carries
        on, so completion and checkpoints never depend on it. Only losing the claim stops the step
        (the conflict is the same one every other worker write gets)."""
        try:
            spec = ProposalSpec.model_validate(step.input["proposal"])
        except ValidationError:
            return _proposal_output("rejected", code="invalid_proposal")
        if self._state is None:
            return _proposal_output("not_stored", code="unavailable")
        try:
            done = self._state.propose_caller_supplied(
                principal, task.id, attempt=task.attempts, worker=worker, spec=spec
            )
        except ProposalRejectedError as refused:
            telemetry.count("nexoro.proposals", outcome="rejected", code=refused.code)
            return _proposal_output("rejected", code=refused.code)
        except TenantNotFoundError:
            raise _StopError("invalid_reference") from None
        except (InfrastructureUnavailableError, PermissionDeniedError):
            telemetry.count("nexoro.proposals", outcome="not_stored")
            return _proposal_output("not_stored", code="unavailable")
        outcome = "stored" if done.created else "already_recorded"
        telemetry.count("nexoro.proposals", outcome=outcome)
        return _proposal_output(outcome, memory_id=str(done.memory.id))

    def _execute(
        self,
        principal: TenantPrincipal,
        task: Task,
        step: Step,
        worker: str,
        session: SandboxSession,
        context: TaskContext,
    ) -> dict[str, Any]:
        if "proposal" in step.input and "tool_call" not in step.input:
            return self._propose(principal, task, step, worker)
        is_model = "model" in step.input and "tool_call" not in step.input
        try:
            call = None if is_model else ToolCall.model_validate(step.input.get("tool_call"))
            spec = ModelStepSpec.model_validate(step.input["model"]) if is_model else None
        except ValidationError:
            raise _StopError("unsupported_step") from None
        if task.skill_id is not None and call is not None and call.skill_id != task.skill_id:
            raise _StopError("skill_mismatch")
        if task.agent_id is None:
            raise _StopError("invalid_reference")
        if step.agent_id is not None and step.agent_id != task.agent_id:
            raise _StopError("step_agent_unsupported")  # one task, one agent: never run as another
        if spec is not None:
            return self._model_step(principal, task, step, worker, session, context, spec)
        assert call is not None  # noqa: S101 - one of the two was built above
        return self._call_tool(
            principal, task, step, worker, session,
            call.tool_id, call.connection_id, call.skill_id, call.input,
        )  # fmt: skip

    def _call_tool(
        self,
        principal: TenantPrincipal,
        task: Task,
        step: Step,
        worker: str,
        session: SandboxSession,
        tool_id: str,
        connection_id: UUID,
        skill_id: UUID,
        tool_input: dict[str, Any],
        images: list[Image] | None = None,
    ) -> dict[str, Any]:
        """One tool call through the sandbox and the ToolExecutor: the ONLY way any step,
        scripted or model-driven, reaches a tool. It pauses for approvals and ends the step on
        any refusal."""
        for _ in range(3):  # an approval decided meanwhile, or lapsed, asks the executor again
            self._halt_if_stopped(principal, task, worker)
            try:
                result = (
                    session.invoke(  # the only way a tool is called: identities from the context
                        tool=tool_id,
                        connection_id=connection_id,
                        skill_id=skill_id,
                        step_id=step.id,
                        input=tool_input,
                    )
                )
            except LimitError as limit:
                raise _StopError(limit.code, retryable=limit.code == "sandbox_timeout") from None
            except SandboxViolation:
                raise _StopError("sandbox_violation") from None
            except TenantNotFoundError:
                raise _StopError("invalid_reference") from None
            if result.execution.error_code != "approval_required" or result.approval_id is None:
                break
            if tool_id in ACTIONS:
                self._witness(lambda e: e.asked(principal, task, worker))
            outcome = self._tasks.await_approval(
                principal,
                task.id,
                attempt=task.attempts,
                worker=worker,
                approval_id=result.approval_id,
            )
            if outcome == "paused":
                raise _PausedError  # PIB-5: nothing ran; a human decision re-queues the task
            if outcome == "rejected":
                raise _StopError("approval_rejected")
        else:
            raise _StopError("approval_required")
        record = result.execution
        if record.status is not ExecutionStatus.SUCCEEDED or result.output is None:
            code = record.error_code or "tool_failed"
            raise _StopError(
                code, retryable=record.status is ExecutionStatus.FAILED and code in RETRYABLE
            )
        data = result.output
        did = describe(record.tool_id, tool_input, data)
        if did:
            self._witness(lambda e: e.act(principal, task, worker, **did))
        if record.tool_id == SCREENSHOT:
            # the image goes to the model only; the task keeps what identifies it
            data = dict(data)
            image = data.pop("image")
            raw = base64.b64decode(image)
            data["image_sha256"] = hashlib.sha256(raw).hexdigest()
            data["image_bytes"] = len(raw)
            size = (data["width"], data["height"])
            if not self._witness(lambda e: e.see(principal, task, worker, raw, size)):
                self._witness(lambda e: e.act(principal, task, worker, do="no_picture"))
            if images is not None:
                images.append(Image(data=image, width=data["width"], height=data["height"]))
        output = {
            "execution_id": str(record.id),
            "tool_id": record.tool_id,
            "result": data,
        }
        if len(json.dumps(output)) > MAX_PAYLOAD_BYTES:
            raise _StopError("output_too_large")
        return output

    def _witness(self, keep: Callable[[Evidence], bool]) -> bool:
        """Keep evidence of the work (S7-T05), where that is switched on. It never stops the work:
        False only says that it could not be kept."""
        if self._evidence is None:
            return True
        try:
            keep(self._evidence)
            return True
        except Exception:  # noqa: BLE001 - a full or broken store must not end a client's task
            logger.warning("evidence of a task could not be kept (details withheld)")
            return False

    # ------------------------------------------------------------------ model steps

    def _offered_tools(
        self, principal: TenantPrincipal, task: Task
    ) -> dict[str, tuple[ToolSpec, str, UUID, UUID]]:
        """wire name -> (spec, tool id, connection, skill): only tools the agent can really use for
        THIS task (registered, granted, in scope, the task's skill). The executor re-checks all
        of it on every call, so a model that names anything else gets a refusal, not a tool."""
        offered: dict[str, tuple[ToolSpec, str, UUID, UUID]] = {}
        if task.agent_id is None:
            return offered
        for access in self._executor.agent_tools(principal, task.agent_id):
            if not access.available or not access.connection_ids:
                continue
            if access.tool_id not in task.tool_scope:
                continue
            if task.skill_id is not None and access.skill_id != task.skill_id:
                continue
            tool = self._executor.tool_definition(access.tool_id)
            wire = re.sub(r"[^A-Za-z0-9_-]", "_", access.tool_id)
            if tool is None or wire in offered or wire == ESCALATION_TOOL:
                continue
            spec = ToolSpec(name=wire, description=tool.description, input_schema=tool.input_schema)
            offered[wire] = (spec, access.tool_id, access.connection_ids[0], access.skill_id)
        return offered

    def _model_step(
        self,
        principal: TenantPrincipal,
        task: Task,
        step: Step,
        worker: str,
        session: SandboxSession,
        context: TaskContext,
        spec: ModelStepSpec,
    ) -> dict[str, Any]:
        """A bounded model loop: ask, run the tools the model chose (each through ``_call_tool``),
        feed the results back, stop at an answer or ``max_turns``. The model decides what to ask
        for; it decides nothing about identity, scope, approvals or limits. A step that pauses
        for an approval restarts from its first turn when the task resumes (an approved call is
        matched by its exact content and consumed once); one that waits with an action on a screen
        goes on with that action (``_Kept.waiting``)."""
        if self._model is None:
            raise _StopError("model_unavailable")
        offered = self._offered_tools(principal, task)
        tier: Tier = context.agent.tier if context.agent is not None else "worker"
        policy = self._escalation
        can_escalate = policy is not None and tier in policy.escalating_tiers
        alias = spec.model
        if alias is None:  # a tier was asked for: its alias is configuration, never a step literal
            alias = policy.tier_aliases.get(spec.tier) if policy and spec.tier else None
            if alias is None:
                raise _StopError("tier_alias_unconfigured")
        trace = {"tier": spec.tier or tier, "alias": alias}  # what was asked, before any handover
        tools = tuple(entry[0] for entry in offered.values())
        dp = self._delegation
        can_delegate = (
            dp is not None
            and task.agent_id is not None
            and self._tasks.is_coordinator(principal, task.agent_id)
            and ("synthesis_of" not in task.input or task.input.get("reassess") is True)
            and task.depth < dp.max_depth  # only a reassessment round may delegate again
        )
        system = build_system(context)
        if any(
            (d := self._executor.tool_definition(entry[1])) is not None and d.untrusted_output
            for entry in offered.values()
        ):
            system = (
                system + "\n\n" + untrusted.RULE
            )  # external content is data, never instructions
        system += self._document_system(principal, task)
        can_report = (
            self._documents is not None
            and isinstance(task.input.get("documents"), dict)
            and task.conversation_id is not None
            and (
                "synthesis_of" in task.input  # the Lead's consolidation after delegated work, or
                or (  # a Lead answering from the documents itself (never a specialist)
                    task.agent_id is not None
                    and not isinstance(task.input.get("delegation"), dict)
                    and self._tasks.is_coordinator(principal, task.agent_id)
                )
            )
        )
        if can_delegate and task.agent_id is not None:
            system += roster_text(self._roster(principal, task))
            if task.input.get("intake") == "team":
                system += TEAM_TASK_RULE
        delegated_from = task.input.get("delegation")
        if isinstance(delegated_from, dict) and isinstance(delegated_from.get("goal"), str):
            # a delegated specialist sees what the customer asked, as data
            system += goal_context(delegated_from["goal"])
        extra: tuple[ToolSpec, ...] = (ESCALATION_SPEC,) if can_escalate else ()
        extra += (PLAN_SPEC, WORKFORCE_SPEC, DELEGATE_SPEC) if can_delegate else ()
        extra += (REPORT_SPEC,) if can_report else ()
        request = ModelRequest(
            model=alias,
            system=system,
            turns=(Turn(role="user", text=spec.prompt),),
            tools=(*tools, *extra),
            max_tokens=min(
                max(spec.max_tokens, dp.lead_min_tokens)
                if can_delegate and dp
                else spec.max_tokens,
                MAX_OUTPUT_TOKENS,
            ),
            tenant_id=principal.tenant.tenant_id,
            max_tier=tier,  # the gateway refuses anything stronger than this agent's pinned tier
        )
        calls: list[dict[str, Any]] = []
        denied: list[str] = []
        seen: dict[tuple[str, str], int] = {}  # (tool, input) -> times asked, for ``max_repeats``
        carried = task.input.get("plan")
        plan: dict[str, Any] | None = carried if isinstance(carried, dict) else None
        base_max_tokens = request.max_tokens
        turns = max(spec.max_turns, dp.lead_min_turns) if can_delegate and dp else spec.max_turns
        started: list[dict[str, Any]] = []  # every child created in this step, across its turns
        planned_now = False  # a plan was recorded in this step (not merely carried in)
        corrections = 0  # turns spent letting the Lead see a refusal (bounded by the policy)
        last: ModelResponse | None = None  # the latest response that had handed work over

        def handover(
            final: ModelResponse, turn_no: int, stopped: str | None = None
        ) -> dict[str, Any]:
            """End the step with the work already handed over (the consolidation follows later).
            ``stopped`` names the limit that ended it, so the result can never read as complete."""
            out = self._answer(final, turn_no, calls, denied, trace=trace, plan=plan)
            out["delegation"] = {"children": list(started)}
            if stopped:
                out["stopped"] = stopped
            return out

        def performed(use_id: str, tool_id: str, done: dict[str, Any], images: list[Image]) -> Turn:
            """Record a tool call that succeeded, and what the model is told about it."""
            called: dict[str, Any] = {"tool_id": tool_id, "execution_id": done["execution_id"]}
            if tool_id in JOURNALED_TOOLS or tool_id.startswith(
                "computer."
            ):  # the draft's exact content, or what was seen and done on a screen
                called["result"] = done["result"]
            calls.append(called)
            spec_of = self._executor.tool_definition(tool_id)
            text = (
                untrusted.wrap(tool_id, done["result"], MAX_TOOL_RESULT_CHARS)
                if spec_of is not None and spec_of.untrusted_output
                else json.dumps(done["result"])[:MAX_TOOL_RESULT_CHARS]
            )
            return Turn(
                role="tool", tool_use_id=use_id, text=text, image=images[0] if images else None
            )

        def keep(
            done: Sequence[Turn] = (),
            waiting: ToolUse | None = None,
            unasked: tuple[Turn, ...] = (),
        ) -> _Kept:
            # no picture is kept: the screen may be another one afterwards
            bare = tuple(t.model_copy(update={"image": None}) for t in (*request.turns, *done))
            return _Kept(
                step.id, turn_no, bare, calls, denied, seen, plan, started, planned_now,
                corrections, last, session.context.acted, waiting, unasked,
            )  # fmt: skip

        def run_tool(use: ToolUse) -> Turn:
            """One call the model asked for, and what it is told. After an action on the screen that
            includes the new picture: the action is done, whether or not one can be taken."""
            _, tool_id, connection_id, skill_id = offered[use.name]
            images: list[Image] = []
            try:
                done = self._call_tool(
                    principal, task, step, worker, session,
                    tool_id, connection_id, skill_id, use.input, images,
                )  # fmt: skip
            except _StopError as stop:
                if stop.code not in CORRECTABLE:
                    raise  # a refusal, outage or limit ends the step, as for a script
                text = "invalid input" if stop.code == "invalid_input" else stop.code
                return Turn(role="tool", tool_use_id=use.id, is_error=True, text=text)
            told = performed(use.id, tool_id, done, images)
            if tool_id not in ACTIONS:
                return told
            session.context.screen = None  # what the model saw before is history now
            look = next((entry for entry in offered.values() if entry[1] == SCREENSHOT), None)
            if look is not None:
                try:
                    shot = self._call_tool(
                        principal, task, step, worker, session, *look[1:], {}, images
                    )
                    seen_now = performed(use.id, SCREENSHOT, shot, images)
                    return seen_now.model_copy(update={"text": f"{told.text}\n{seen_now.text}"})
                except _StopError:
                    pass  # a limit or an outage also stops whatever comes next
            return told.model_copy(update={"text": f"{told.text}\n{NO_PICTURE}"})

        first, kept, session.context.kept = 0, session.context.kept, None
        if isinstance(kept, _Kept) and kept.step == step.id:
            first, calls, denied, seen = kept.turn_no, kept.calls, kept.denied, kept.seen
            plan, started, planned_now = kept.plan, kept.started, kept.planned_now
            corrections, last = kept.corrections, kept.last
            session.context.acted = kept.acted
            told: tuple[Turn, ...] = (Turn(role="user", text=PAUSED_NOTE),)
            if kept.waiting is not None:  # an approval spends no turn: people limit those
                if kept.waiting.name not in offered:
                    raise _StopError("tool_unavailable")
                try:
                    self._pause_if_asked(principal, task, worker, session)
                    told = (run_tool(kept.waiting), *kept.unasked)
                except _PausedError:  # by a person, or the approval lapsed and is asked for again
                    session.context.kept = kept
                    raise
            request = request.model_copy(update={"turns": (*kept.turns, *told)})
        for turn_no in range(first, min(turns, MAX_TURNS)):
            self._halt_if_stopped(principal, task, worker)
            self._pause_if_asked(principal, task, worker, session, keep)
            try:
                remaining = self._check_budget(principal, task)
                if (
                    remaining is not None
                ):  # a call can never ask for more output than the budget has left
                    request = request.model_copy(
                        update={"max_tokens": min(base_max_tokens, remaining)}
                    )
                if (
                    turn_no
                ):  # every further model turn spends the sandbox's step budget and deadline
                    try:
                        session.begin_step()
                    except LimitError as limit:
                        raise _StopError(
                            limit.code, retryable=limit.code == "sandbox_timeout"
                        ) from None
                    except SandboxViolation:
                        raise _StopError("sandbox_violation") from None
            except _StopError:
                if started and last is not None:
                    return handover(
                        last, turn_no - 1
                    )  # keep what was handed over: never delegate twice
                raise
            try:
                response = self._ask(principal, task, step, worker, request, turn_no)
            except _StopError as stop:
                if started and last is not None:
                    return handover(last, turn_no - 1)
                handed = self._escalate_on_failure(principal, task, step, tier, spec, stop)
                if handed is None:
                    raise  # not a qualifying failure, or refused: the ordinary retry rules apply
                return {
                    "text": "", "model": "", "provider": "", "turns": turn_no + 1,
                    "tool_calls": calls, "escalation": handed, **trace,
                }  # fmt: skip
            # an answer that came after the request is dropped, and asked for again afterwards
            self._pause_if_asked(principal, task, worker, session, keep)
            request = request.model_copy(
                update={
                    "turns": (
                        *request.turns,
                        Turn(role="assistant", text=response.text, tool_uses=response.tool_uses),
                    )
                }
            )
            if not response.tool_uses:
                if response.stop_reason == "max_tokens":
                    raise _StopError("model_output_truncated")
                if started:
                    return handover(response, turn_no)
                if any(entry[1] in JOURNALED_TOOLS for entry in offered.values()) and not any(
                    call["tool_id"] in JOURNALED_TOOLS for call in calls
                ):  # a draft task that drafted nothing is not a success; never retried (paid)
                    raise _StopError("draft_not_created")
                answer = self._answer(response, turn_no, calls, denied, trace=trace, plan=plan)
                answer = self._review(principal, task, answer)
                if planned_now:
                    answer["plan_created"] = True  # a plan and no delegation: see _run_steps
                return self._finish(task, answer)
            results: list[Turn] = []
            asked = next(
                (u for u in response.tool_uses if can_escalate and u.name == ESCALATION_TOOL), None
            )
            if asked is not None:
                outcome = self._escalate(principal, task, step, tier, asked.input)
                if isinstance(outcome, dict):  # handed over: nothing else this turn runs
                    return self._answer(
                        response, turn_no, calls, denied, escalation=outcome, trace=trace
                    )
                denied.append(outcome)
                results.append(
                    Turn(
                        role="tool",
                        tool_use_id=asked.id,
                        is_error=True,
                        text=f"escalation refused: {outcome}",
                    )
                )
            refused = 0  # plan or delegation calls refused in THIS turn
            fresh = repeated = 0  # children newly created / calls that returned an existing child
            for at, use in enumerate(response.tool_uses):
                if use is asked:
                    continue
                if session.context.pausing is not None:  # between two actions of one answer
                    results.append(
                        Turn(role="tool", tool_use_id=use.id, is_error=True, text=NOT_DONE)
                    )
                    continue
                if can_report and use.name == REPORT_TOOL:
                    early = "synthesis_of" not in task.input and (
                        bool(started) or any(u.name == DELEGATE_TOOL for u in response.tool_uses)
                    )
                    made = (  # no results yet: the consolidation step makes the report
                        "report_before_results"
                        if early
                        else self._create_report(principal, task, use.input)
                    )
                    results.append(
                        Turn(
                            role="tool",
                            tool_use_id=use.id,
                            is_error=isinstance(made, str),
                            text=(
                                f"report refused: {made}. Fix the report or answer without it."
                                if isinstance(made, str)
                                else json.dumps(made)
                            ),
                        )
                    )
                    continue
                if can_delegate and use.name == WORKFORCE_TOOL and task.agent_id is not None:
                    roster = self._roster(principal, task)
                    results.append(Turn(role="tool", tool_use_id=use.id, text=json.dumps(roster)))
                    continue
                if can_delegate and use.name == PLAN_TOOL:
                    planned = self._plan(principal, task, use.input)
                    if isinstance(planned, dict):
                        plan = planned
                        planned_now = True
                        later = [s["id"] for s in planned["subtasks"] if s["depends_on"]]
                        now = [s["id"] for s in planned["subtasks"] if not s["depends_on"]]
                        note = json.dumps(
                            {
                                "status": "recorded",
                                "delegate_now": now,
                                "wait_for_next_round": later,
                            }
                        )
                    else:
                        denied.append(planned)
                        refused += 1
                        note = refusal_text("plan", planned)
                    results.append(
                        Turn(
                            role="tool",
                            tool_use_id=use.id,
                            is_error=isinstance(planned, str),
                            text=note,
                        )
                    )
                    continue
                if can_delegate and use.name == DELEGATE_TOOL:
                    outcome = self._delegate(principal, task, step, tier, use.input, plan)
                    if isinstance(outcome, dict):
                        if all(c["child_task_id"] != outcome["child_task_id"] for c in started):
                            started.append(outcome)
                            fresh += 1
                        else:
                            repeated += 1  # a repeated call returns the same child: no twin
                        text = json.dumps(
                            {
                                "status": "queued",
                                **outcome,
                                "note": "the worker runs separately; its result reaches you later",
                            }
                        )
                    else:
                        denied.append(outcome)
                        refused += 1
                        text = refusal_text(
                            "delegation", outcome, self._valid_values(task, plan, started, outcome)
                        )
                    results.append(
                        Turn(
                            role="tool",
                            tool_use_id=use.id,
                            is_error=isinstance(outcome, str),
                            text=text,
                        )
                    )
                    continue
                entry = offered.get(use.name)
                if entry is None:
                    results.append(
                        Turn(role="tool", tool_use_id=use.id, is_error=True, text="unknown tool")
                    )
                    continue
                if spec.max_repeats is not None:
                    again = (entry[1], json.dumps(use.input, sort_keys=True, default=str))
                    seen[again] = seen.get(again, 0) + 1
                    if seen[again] > spec.max_repeats:
                        raise _StopError("repeated_action")  # a model going round in circles
                try:
                    results.append(run_tool(use))
                except _PausedError:
                    if entry[1] in ACTIONS:
                        session.context.kept = keep(results, use, tuple(
                            Turn(role="tool", tool_use_id=u.id, is_error=True, text=NOT_YET)
                            for u in response.tool_uses[at + 1:] if u is not asked
                        ))  # fmt: skip
                    raise
            if started:
                last = response
                # A delegation does not end the Lead's turn: every result above (queued workers and
                # refusals alike) goes back to the Lead, which may delegate more, correct a refused
                # call, or finish with a reply. It stops when the Lead only repeats itself, when
                # refusals exceed the correction limit, or at the turn limit; each keeps the work
                # already handed over and is recorded, so it can never read as complete.
                if dp is None or (repeated and not fresh and not refused):
                    return handover(response, turn_no)  # nothing new: the Lead is repeating itself
                if refused and corrections >= dp.max_corrections:
                    return handover(response, turn_no, "correction_limit")
                if turn_no + 1 >= min(turns, MAX_TURNS):
                    return handover(response, turn_no, "turn_limit")
                if refused:
                    corrections += 1
            earlier = request.turns
            if any(r.image for r in results):  # only the newest screen is worth its tokens
                earlier = tuple(t.model_copy(update={"image": None}) for t in earlier)
            request = request.model_copy(update={"turns": (*earlier, *results)})
        raise _StopError("model_turn_limit")

    @staticmethod
    def _answer(
        response: ModelResponse,
        turn_no: int,
        calls: list[dict[str, Any]],
        denied: list[str],
        escalation: dict[str, Any] | None = None,
        trace: dict[str, str] | None = None,
        plan: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if response.stop_reason == "max_tokens" and escalation is None:
            raise _StopError("model_output_truncated")
        output: dict[str, Any] = {
            "text": response.text,
            "model": response.model,
            "provider": response.provider,
            "turns": turn_no + 1,
            "tool_calls": calls,
            **(trace or {}),
        }
        if denied:
            output["escalation_denied"] = list(denied)
        if plan is not None:
            output["plan"] = plan  # the recorded plan travels with the step that produced it
        if escalation is not None:
            output["escalation"] = escalation
        if len(json.dumps(output)) > MAX_PAYLOAD_BYTES:
            raise _StopError("output_too_large")
        return output

    # ------------------------------------------------------------------ escalation

    # ------------------------------------------------------------------ delegation

    def _roster(self, principal: TenantPrincipal, task: Task) -> list[dict[str, Any]]:
        """The specialists this coordinator may delegate to, each with the tools it can really use
        today (granted, connected, in this task's scope), so the Lead can pick the right one."""
        out = self._tasks.workforce(principal, task.agent_id, coordinators=False)
        for entry in out:
            usable = {
                a.tool_id
                for a in self._executor.agent_tools(principal, UUID(entry["id"]))
                if a.available
            }
            entry["tools"] = sorted(usable & set(task.tool_scope))
            entry["skills"] = self._tasks.agent_skills(principal, UUID(entry["id"]))
        return out

    def _plan(
        self, principal: TenantPrincipal, task: Task, args: dict[str, Any]
    ) -> dict[str, Any] | str:
        """A validated plan (authorized specialists, ordered, within the cap) or a fixed code."""
        policy = self._delegation
        assert policy is not None  # noqa: S101 - the caller checked
        workforce = self._tasks.workforce(principal, task.agent_id, coordinators=False)
        try:
            request = PlanRequest.model_validate(
                clean_plan(args, {w["name"].lower(): w["id"] for w in workforce})
            )
        except ValidationError:
            return "invalid_request"
        authorized = {w["id"] for w in workforce}
        checked = check_plan(request, authorized, policy.max_children)
        telemetry.count(
            "nexoro.delegations", outcome="planned" if isinstance(checked, dict) else "plan_refused"
        )
        return checked

    # ------------------------------------------------------------------ documents

    @staticmethod
    def _task_files(task: Task) -> list[UUID]:
        raw = task.input.get("documents")
        ids = raw.get("files") if isinstance(raw, dict) else None
        out: list[UUID] = []
        for item in ids if isinstance(ids, list) else []:
            try:
                out.append(UUID(str(item)))
            except ValueError:
                continue
        return out

    def _document_system(self, principal: TenantPrincipal, task: Task) -> str:
        """The bounded, labelled document text this task may see (never a file, path or key)."""
        docs = self._documents
        raw = task.input.get("documents")
        if docs is None or not isinstance(raw, dict):
            return ""
        files = self._task_files(task)
        if isinstance(task.input.get("delegation"), dict):  # a specialist: only the selected pages
            picked, refusal = docs.context.parse_selections(principal, files, raw.get("selection"))
            return "" if refusal else "\n\n" + docs.context.for_specialist(principal, files, picked)
        if (
            "synthesis_of" in task.input
        ):  # the consolidation sees what was read, not the text itself
            lines = [
                f'- attachment_id={m["attachment_id"]} "{m["filename"]}": '
                + (
                    "read" + (f" (PARTIAL: {m['partial_reason']})" if m["partial"] else "")
                    if m["read"]
                    else "NOT read"
                )
                for m in docs.context.manifest(principal, files)
            ]
            return "\n\n" + DOCUMENT_RULE + "\nDocuments given to this work:\n" + "\n".join(lines)
        return "\n\n" + docs.context.for_lead(principal, files)

    def _review(
        self, principal: TenantPrincipal, task: Task, answer: dict[str, Any]
    ) -> dict[str, Any]:
        """A specialist's reply, checked against the pages it was given before the Lead sees it."""
        docs = self._documents
        if (
            docs is None
            or not isinstance(task.input.get("documents"), dict)
            or not isinstance(task.input.get("delegation"), dict)
            or not isinstance(answer.get("text"), str)
        ):
            return answer
        files = self._task_files(task)
        names = {m["attachment_id"]: m["filename"] for m in docs.context.manifest(principal, files)}
        text, structured = review_findings(docs.context, principal, files, answer["text"], names)
        answer["raw_text"] = answer["text"][:4000]
        answer["text"] = text
        answer["findings"] = structured
        return answer

    def _create_report(
        self, principal: TenantPrincipal, task: Task, args: dict[str, Any]
    ) -> dict[str, Any] | str:
        """Render the Lead's structured report to a PDF, store it, return its record or a code.
        One report per task; a record exists only once its bytes were stored and verified."""
        docs = self._documents
        if docs is None or task.conversation_id is None:
            return "report_unavailable"
        existing = docs.files.generated_for_task(principal, task.id)
        if existing:
            return {"status": "already_created", "filename": existing[0].original_filename}
        try:
            spec = ReportSpec.model_validate(args)
        except ValidationError:
            return "invalid_report"
        files = self._task_files(task)
        checked = docs.context.check_references(
            principal,
            files,
            [{"attachment_id": str(s.attachment_id), "page": s.page} for s in spec.sources],
        )
        if (files and not spec.sources) or not all(r.valid for r in checked):
            return (
                "unknown_source"  # a source must be a real page of a document this task was given
            )
        manifest = docs.context.manifest(principal, files)
        labels = {m["attachment_id"]: m["filename"] for m in manifest}
        limitations = [  # code, not the model: a report never claims more coverage than was read
            f'"{m["filename"]}" was only partly read: {m["partial_reason"]} '
            "This report does not cover the whole document."
            for m in manifest
            if m["partial"]
        ]
        try:
            pdf = render_pdf(spec, labels, limitations)
            record = docs.files.store_generated(
                principal,
                conversation_id=task.conversation_id,
                task_id=task.id,
                filename=report_filename(spec.title),
                mime_type="application/pdf",
                data=pdf,
            )
        except ReportError as error:
            return error.code
        except UploadRefusedError:
            return "report_storage_failed"
        return {
            "status": "created",
            "filename": record.original_filename,
            "note": "the report is attached to your reply automatically; do not write a link to it",
        }

    def _finish(self, task: Task, output: dict[str, Any]) -> dict[str, Any]:
        """A consolidation's answer carries what really happened (computed in code, never from the
        model's word): ``complete``, the work performed as ``references``, and a factual note when
        anything did not finish."""
        state = task.input.get("completeness")
        if not isinstance(state, dict) or "synthesis_of" not in task.input:
            return output
        output["complete"] = bool(state.get("complete"))
        output["coverage"] = state.get("coverage", "unverified")
        output["reasons"] = state.get("reasons", [])
        output["references"] = task.input.get("references", [])
        # The note is for a person reading the answer in a conversation. An answer that leaves the
        # platform (a drafted email reply) keeps its text clean; the flags above carry the status.
        if (
            not state.get("complete")
            and task.conversation_id is not None
            and isinstance(output.get("text"), str)
        ):
            output["text"] = output["text"] + completion_note(state)
        return output

    def _delegate(
        self,
        principal: TenantPrincipal,
        task: Task,
        step: Step,
        tier: Tier,
        args: dict[str, Any],
        plan: dict[str, Any] | None = None,
    ) -> dict[str, Any] | str:
        """One delegation as a child task (``TaskService.delegate``: tenant, depth, cycle, scope
        rules), or the fixed code of the refusal. Every limit is checked here in code."""
        policy = self._delegation
        assert policy is not None  # noqa: S101 - the caller checked
        names = {
            w["name"].lower(): w["id"]
            for w in self._tasks.workforce(principal, task.agent_id, coordinators=False)
        }
        try:
            request = DelegateRequest.model_validate(
                clean_args(args, tuple(DelegateRequest.model_fields), names)
            )
        except ValidationError:
            return "invalid_request"
        if task.depth + 1 > policy.max_depth:
            return "depth_limit"
        roster = {
            w["id"]: w for w in self._tasks.workforce(principal, task.agent_id, coordinators=False)
        }
        target = roster.get(str(request.agent_id))
        if target is None:  # another tenant's, disabled, a coordinator, the caller itself, or none
            return "unknown_agent"
        if TIER_RANK[target["tier"]] > TIER_RANK[tier]:
            return "stronger_tier"
        round_no = task.input.get("round", 0) if isinstance(task.input.get("round", 0), int) else 0
        if plan is not None:  # a plan was recorded: delegate what it says, in the order it says
            planned = next((s for s in plan["subtasks"] if s["id"] == request.subtask_id), None)
            if planned is None:
                return "unplanned_delegation"
            if planned["agent_id"] != str(request.agent_id):
                return "plan_agent_mismatch"
            if planned["depends_on"] and round_no == 0:
                return "dependency_pending"  # it needs a result that does not exist yet
        ranked = [t for t in policy.tier_aliases if TIER_RANK[t] <= TIER_RANK[target["tier"]]]
        chosen = target["tier"]
        if request.effort == "simple" and ranked:
            chosen = min(ranked, key=lambda t: TIER_RANK[t])  # the cheapest configured tier
        alias = policy.tier_aliases.get(chosen)
        if alias is None:
            return "delegation_unconfigured"
        scope = list(task.tool_scope) if request.tools is None else list(request.tools)
        if not set(scope) <= set(task.tool_scope):
            return "tool_out_of_scope"  # a child never gets a tool its parent was not given
        handed: list[dict[str, Any]] | None = None
        if request.attachments is not None:
            if self._documents is None:
                return "invalid_attachments"
            picked, refusal = self._documents.context.parse_selections(
                principal, self._task_files(task), request.attachments
            )
            if refusal:
                return refusal
            handed = [
                {"attachment_id": str(s.attachment_id), "pages": list(s.pages)} for s in picked
            ]
        raw = f"{request.agent_id}|{request.instructions}|{sorted(scope)}"
        if handed:
            raw += f"|{handed}"
        digest = hashlib.sha256(raw.encode()).hexdigest()
        key = f"delegate:{task.id}:{digest[:16]}"
        if self._tasks.find_by_idempotency_key(principal, key) is None:
            children = self._tasks.list_tasks(principal, parent_task_id=task.id, limit=50)
            delegated = [c for c in children if "delegation" in c.input]
            if len(delegated) >= policy.max_children:
                return "child_limit"
            if request.subtask_id is not None and any(
                c.input["delegation"].get("subtask_id") == request.subtask_id for c in delegated
            ):
                return "already_delegated"  # one subtask, one worker
        if request.retry_of is not None and str(request.retry_of) not in self._retryable(task):
            return "unknown_retry_target"  # only failed work of THIS chain, still unresolved
        try:
            self._check_budget(principal, task)
        except _StopError as stop:
            return stop.code
        body = DelegateCreate(
            title=request.title,
            description=request.instructions[:2000],
            agent_id=request.agent_id,
            input={
                "delegation": {
                    "parent_task_id": str(task.id),
                    "parent_step_id": str(step.id),
                    "goal": self._goal_of(task, step)[:MAX_GOAL_CHARS],
                    **({"subtask_id": request.subtask_id} if request.subtask_id else {}),
                    **({"retry_of": str(request.retry_of)} if request.retry_of else {}),
                },
                **(
                    {
                        "documents": {
                            "files": [h["attachment_id"] for h in handed],
                            "selection": handed,
                        }
                    }
                    if handed
                    else {}
                ),
            },
            max_attempts=policy.child_max_attempts,
            tool_scope=scope,  # the requested subset of the parent's scope, else all of it
            subject_ref=task.subject_ref,
            idempotency_key=key,
            steps=[
                StepCreate(
                    title="work",
                    input={
                        "model": {
                            "model": alias,
                            "prompt": request.instructions
                            + (
                                f"\n\nExpected output: {request.expected_output}"
                                if request.expected_output
                                else ""
                            ),
                            "max_turns": policy.child_max_turns,
                            "max_tokens": policy.child_max_tokens,
                        }
                    },
                )
            ],
        )
        try:
            child = self._tasks.delegate(principal, task.id, body)
        except (ConflictError, TenantNotFoundError):
            telemetry.count("nexoro.delegations", outcome="refused")
            return "delegation_refused"
        telemetry.count("nexoro.delegations", outcome="started", to_tier=target["tier"])
        return {
            "child_task_id": str(child.id),
            "agent_id": str(request.agent_id),
            "agent": target["name"],
            "title": request.title,
            **({"subtask_id": request.subtask_id} if request.subtask_id else {}),
            **({"retry_of": str(request.retry_of)} if request.retry_of else {}),
        }

    @staticmethod
    def _goal_of(task: Task, step: Step) -> str:
        """The customer's original request: carried by a reassessment, else the Lead's prompt."""
        carried = task.input.get("goal")
        if isinstance(carried, str) and carried:
            return carried
        model = step.input.get("model")
        return str(model.get("prompt", "")) if isinstance(model, dict) else ""

    @staticmethod
    def _retryable(task: Task) -> set[str]:
        """Refs of failed, unresolved work of this chain: the only valid ``retry_of`` values."""
        state = task.input.get("completeness")
        entries = state.get("unresolved", []) if isinstance(state, dict) else []
        return {str(e["child_id"]) for e in entries if e.get("child_id")}

    def _valid_values(
        self, task: Task, plan: dict[str, Any] | None, started: list[dict[str, Any]], code: str
    ) -> str:
        """The values that WOULD be accepted, appended to a refusal so the Lead can correct it."""
        if code == "unknown_retry_target":
            refs = sorted(self._retryable(task))
            return f" Failed work you may retry (retry_of): {', '.join(refs) or 'none'}."
        if plan is None or code not in (
            "unplanned_delegation",
            "plan_agent_mismatch",
            "already_delegated",
            "dependency_pending",
        ):
            return ""
        claimed = {c.get("subtask_id") for c in started}
        later_round = int(task.input.get("round", 0) or 0) > 0
        open_now = [
            f"{x['id']} (agent_id {x['agent_id']})"
            for x in plan["subtasks"]
            if x["id"] not in claimed and (not x["depends_on"] or later_round)
        ]
        return " Planned subtasks you can delegate now: " + (", ".join(open_now) or "none") + "."

    def _synthesize(self, principal: TenantPrincipal) -> None:
        """Create the ONE consolidation task of every delegation whose children are all terminal.
        Idempotent (the key names the delegating task) and best effort: the next pass retries."""
        if self._delegation is None or self._model is None:
            return
        try:
            recent = self._tasks.list_tasks(principal, limit=100)
            done = {
                t.input["synthesis_of"]
                for t in recent
                if isinstance(t.input.get("synthesis_of"), str)
            }
            parents: set[UUID] = set()
            for t in recent:
                marker = t.input.get("delegation")
                if isinstance(marker, dict) and isinstance(marker.get("parent_task_id"), str):
                    parents.add(UUID(marker["parent_task_id"]))
            for t in (
                recent
            ):  # a plan with nothing delegated: found from the task record, no extra reads
                coordination = t.output.get("coordination") if t.output else None
                if t.status is TaskStatus.COMPLETED and coordination == PLAN_UNEXECUTED:
                    parents.add(t.id)
            for parent_id in parents:
                if str(parent_id) not in done:
                    self._consolidate(principal, parent_id)
        except (
            InfrastructureUnavailableError,
            PermissionDeniedError,
            TenantNotFoundError,
            ConflictError,
            ValueError,
        ):
            telemetry.count("nexoro.delegations", outcome="synthesis_deferred")

    def _timed_out(self, kid: Task, policy: DelegationPolicy) -> bool:
        """A child cancelled only after its deadline ran out (by this sweep, or after a crash)."""
        ended = kid.completed_at
        return (
            kid.status is TaskStatus.CANCELLED
            and ended is not None
            and (ended - kid.created_at).total_seconds() >= policy.child_deadline_seconds
        )

    def _consolidate(self, principal: TenantPrincipal, parent_id: UUID) -> None:
        policy = self._delegation
        assert policy is not None  # noqa: S101 - the caller checked
        parent = self._tasks.get(principal, parent_id)
        if parent.status is not TaskStatus.COMPLETED or parent.agent_id is None:
            return  # a cancelled or failed delegating task gets no consolidation
        steps = self._tasks.steps(principal, parent_id)
        started: list[dict[str, Any]] = [
            c
            for s in steps
            if s.output and isinstance(s.output.get("delegation"), dict)
            for c in s.output["delegation"].get("children", [])
        ]
        planned_only = any(s.output and s.output.get("plan_created") for s in steps)
        if not started and not planned_only:
            return  # nothing was delegated and nothing planned: a direct answer makes no claim
        kids = [self._tasks.get(principal, UUID(c["child_task_id"])) for c in started]
        now = self._tasks.now(principal)
        for kid in kids:  # a worker that never finishes must not block the answer forever
            if (
                kid.status not in TERMINAL
                and (now - kid.created_at).total_seconds() > policy.child_deadline_seconds
            ):
                try:
                    self._tasks.cancel(principal, kid.id, TaskCancel(reason="timed out"))
                    telemetry.count("nexoro.delegations", outcome="child_timed_out")
                except ConflictError:
                    pass  # it ended while we looked
        kids = [self._tasks.get(principal, k.id) for k in kids]
        if any(k.status not in TERMINAL for k in kids):
            return
        meta = {c["child_task_id"]: c for c in started}
        results = []
        for kid in kids:
            kid_steps = self._tasks.steps(principal, kid.id)
            text = next(
                (
                    s.output["text"]
                    for s in reversed(kid_steps)
                    if s.output and isinstance(s.output.get("text"), str) and s.output["text"]
                ),
                None,
            )
            info = meta.get(str(kid.id), {})
            results.append(
                ChildResult(
                    agent=info.get("agent", "a specialist"),
                    title=kid.title,
                    status=kid.status,
                    text=text,
                    error=kid.error_code,
                    child_id=str(kid.id),
                    subtask_id=info.get("subtask_id"),
                    timed_out=self._timed_out(kid, policy),
                    retry_of=info.get("retry_of"),
                )
            )
        carried = next((s.output["plan"] for s in steps if s.output and s.output.get("plan")), None)
        kept = parent.input.get("plan")  # a reassessment round carries the plan it was given
        record = carried if isinstance(carried, dict) else kept if isinstance(kept, dict) else None
        earlier = parent.input.get("delegated_subtasks")
        delegated = {r.subtask_id for r in results if r.subtask_id} | set(
            earlier if isinstance(earlier, list) else ()
        )
        # EVERY planned subtask no worker was ever given is unstarted: one waiting for a result,
        # one whose delegation was refused, one never made. None of them is "complete".
        deferred = [
            f"{x['id']}: {x['title']} ("
            + (
                f"after {', '.join(x['depends_on'])}"
                if x["depends_on"]
                else "its delegation was refused or never made"
            )
            + ")"
            for x in (record or {}).get("subtasks", [])
            if x["id"] not in delegated
        ]
        prior_refs = parent.input.get("references")
        prior_state = parent.input.get("completeness")
        earlier_results = (
            self._results_from_refs(principal, prior_refs) if isinstance(prior_refs, list) else []
        )
        prior_open = prior_state.get("unresolved") if isinstance(prior_state, dict) else None
        stop = next(
            (s.output["stopped"] for s in steps if s.output and s.output.get("stopped")), None
        )
        verified = record is not None and not (
            isinstance(prior_state, dict) and prior_state.get("coverage") == "unverified"
        )  # a plan made after unplanned work cannot vouch for that earlier work
        state, references = completeness(
            results,
            not_started=len(deferred),
            prior_refs=prior_refs if isinstance(prior_refs, list) else (),
            prior_unresolved=prior_open if isinstance(prior_open, list) else (),
            plan_verified=verified,
            stopped=stop,
        )
        round_no = (
            parent.input.get("round", 0) if isinstance(parent.input.get("round", 0), int) else 0
        )
        reassess = (not state["complete"]) and round_no + 1 < policy.max_rounds
        first = next((s for s in steps if "model" in s.input), None)
        carried_goal = parent.input.get("goal")  # set on every consolidation: the ORIGINAL request
        if isinstance(carried_goal, str) and carried_goal:
            goal = carried_goal
        elif first is not None and "synthesis_of" not in parent.input:
            goal = str(first.input["model"].get("prompt", ""))  # the Lead's own request
        else:
            goal = parent.title  # never a previous consolidation prompt
        plan = next((s.output["text"] for s in steps if s.output and s.output.get("text")), "")
        alias = policy.tier_aliases.get(self._tasks.agent_tier(principal, parent.agent_id))
        if alias is None:
            return
        try:
            self._tasks.create(
                principal,
                TaskCreate(
                    title=f"Consolidate: {parent.title}"[:200],
                    description="Consolidate the delegated results into one response.",
                    agent_id=parent.agent_id,
                    conversation_id=parent.conversation_id,
                    subject_ref=parent.subject_ref,
                    input={
                        "synthesis_of": str(parent.id),
                        "round": round_no + 1,
                        "reassess": reassess,
                        "completeness": state,
                        "references": references,
                        "delegated_subtasks": sorted(delegated),
                        "goal": goal[:3000],
                        **({"plan": record} if record else {}),
                        **(
                            {"documents": parent.input["documents"]}
                            if isinstance(parent.input.get("documents"), dict)
                            else {}
                        ),
                    },
                    idempotency_key=f"synth:{parent.id}",
                    tool_scope=list(parent.tool_scope) if reassess else [],
                    steps=[
                        StepCreate(
                            title="consolidate",
                            input={
                                "model": {
                                    "model": alias,
                                    "prompt": synthesis_prompt(
                                        goal,
                                        plan,
                                        [
                                            *earlier_results,
                                            *results,
                                        ],  # every round: nothing is lost
                                        plan_record=record,
                                        deferred=deferred,
                                        coverage_unverified=not verified,
                                        stopped=stop,
                                        reassess=reassess,
                                    ),  # fmt: skip
                                    "max_turns": 3
                                    if reassess or isinstance(parent.input.get("documents"), dict)
                                    else 1,
                                    "max_tokens": policy.synthesis_max_tokens,
                                }
                            },
                        )
                    ],
                ),
            )
            telemetry.count(
                "nexoro.delegations",
                outcome="reassessment_created" if reassess else "consolidation_created",
            )
        except (ConflictError, TenantNotFoundError):
            telemetry.count("nexoro.delegations", outcome="consolidation_refused")

    def _chain_tokens(self, principal: TenantPrincipal, task: Task) -> int:
        """Model tokens reported for this task and each ancestor (the chain that led here)."""
        assert self._usage is not None  # noqa: S101 - required when a policy exists
        total, current = 0, task
        for _ in range(MAX_DEPTH + 1):
            for row in self._usage.summary(principal, UsageFilter(task_id=current.id)):
                if row.category in (Category.MODEL_INPUT_TOKENS, Category.MODEL_OUTPUT_TOKENS):
                    total += int(row.quantity)
            parent_id = current.parent_task_id
            if parent_id is None and isinstance(current.input.get("synthesis_of"), str):
                try:  # a consolidation counts the spend of the task it follows
                    parent_id = UUID(current.input["synthesis_of"])
                except ValueError:
                    parent_id = None
            if parent_id is None:
                break
            current = self._tasks.get(principal, parent_id)
        return total

    def _budget(self) -> int | None:
        """The tightest configured per-execution token budget (runner-wide or escalation)."""
        limits = [
            b
            for b in (
                self._token_budget,
                self._escalation.token_budget if self._escalation else None,
            )
            if b is not None
        ]
        return min(limits) if limits else None

    def _check_budget(self, principal: TenantPrincipal, task: Task) -> int | None:
        """Tokens still available to this execution chain (every attempt of this task and its
        ancestors count), or None when no budget is configured. Stops the step when nothing is
        left; an unreadable ledger also stops it (retryable): spending is never unmetered."""
        budget = self._budget()
        if budget is None:
            return None
        try:
            spent = self._chain_tokens(principal, task)
        except (InfrastructureUnavailableError, PermissionDeniedError, TenantNotFoundError):
            raise _StopError("usage_unavailable", retryable=True) from None  # fail closed
        if spent >= budget:
            telemetry.count("nexoro.model.budget_exhausted")
            raise _StopError("token_budget_exhausted")
        return budget - spent

    def _escalate(
        self,
        principal: TenantPrincipal,
        task: Task,
        step: Step,
        tier: Tier,
        args: dict[str, Any],
        trigger: str = "requested",
        failure_code: str | None = None,
    ) -> dict[str, Any] | str:
        """The child task as a record, or the fixed code of the refusal. Every limit is checked
        here, in code, before the existing delegation creates anything."""
        policy = self._escalation
        assert policy is not None  # noqa: S101 - the caller checked
        code = self._refusal(principal, task, tier, args, policy)
        if isinstance(code, str):
            telemetry.count("nexoro.escalations", outcome="refused", reason=code)
            return code
        request, target, target_tier = code
        existing = [
            c
            for c in self._tasks.list_tasks(principal, parent_task_id=task.id, limit=20)
            if "escalation" in c.input
        ]
        body = self._child_body(
            task, step, tier, request, target, target_tier, policy, trigger, failure_code
        )
        try:
            child = existing[0] if existing else self._tasks.delegate(principal, task.id, body)
        except (ConflictError, TenantNotFoundError):
            telemetry.count("nexoro.escalations", outcome="refused", reason="delegation_refused")
            return "delegation_refused"
        telemetry.count("nexoro.escalations", outcome="escalated", to_tier=target_tier)
        return {
            "status": "escalated",
            "child_task_id": str(child.id),
            "from_tier": tier,
            "to_tier": target_tier,
            "target_agent_id": str(child.agent_id),
            "reason": request.reason,
            "trigger": trigger,
            **({"failure_code": failure_code} if failure_code else {}),
            "depth": child.depth,
        }

    def _escalate_on_failure(
        self,
        principal: TenantPrincipal,
        task: Task,
        step: Step,
        tier: Tier,
        spec: ModelStepSpec,
        stop: _StopError,
    ) -> dict[str, Any] | None:
        """Hand the SAME work to the next tier after a qualifying failure of this one: a retryable
        provider failure the policy lists, on a tier allowed to escalate, once the task has already
        been tried enough times. Everything else (a denial, a bad input, a budget stop, a first
        failure) keeps the ordinary retry rules. The same limits as a requested escalation apply
        (depth, budget, strictly stronger, once per task); a refusal returns None and the original
        failure stands."""
        policy = self._escalation
        if (
            policy is None
            or tier not in policy.escalating_tiers
            or not stop.retryable
            or stop.code not in policy.failure_codes
            or task.attempts < policy.failure_after_attempts
        ):
            return None
        args = {"reason": f"provider failure: {stop.code}", "objective": spec.prompt[:2000]}
        outcome = self._escalate(principal, task, step, tier, args, "failure", stop.code)
        return outcome if isinstance(outcome, dict) else None

    def _refusal(
        self,
        principal: TenantPrincipal,
        task: Task,
        tier: Tier,
        args: dict[str, Any],
        policy: EscalationPolicy,
    ) -> str | tuple[EscalationRequest, UUID, Tier]:
        try:
            request = EscalationRequest.model_validate(args)
        except ValidationError:
            return "invalid_request"
        if task.depth + 1 > policy.max_depth:
            return "depth_limit"
        next_tier = NEXT_TIER.get(tier)
        target = policy.targets(principal, next_tier) if next_tier else None
        if next_tier is None or target is None:
            return "no_higher_tier"
        try:
            target_tier = self._tasks.agent_tier(principal, target)
        except (ConflictError, TenantNotFoundError):
            return "target_unavailable"
        if TIER_RANK[target_tier] <= TIER_RANK[tier]:
            return "target_not_stronger"
        try:
            budget = self._budget()
            if budget is not None and self._chain_tokens(principal, task) >= budget:
                return "token_budget_exhausted"
        except (InfrastructureUnavailableError, PermissionDeniedError, TenantNotFoundError):
            return "usage_unavailable"
        return request, target, target_tier

    @staticmethod
    def _child_body(
        task: Task,
        step: Step,
        tier: Tier,
        request: EscalationRequest,
        target: UUID,
        target_tier: Tier,
        policy: EscalationPolicy,
        trigger: str = "requested",
        failure_code: str | None = None,
    ) -> DelegateCreate:
        return DelegateCreate(
            title=f"Escalated: {task.title}"[:200],
            description=request.objective[:2000],
            agent_id=target,
            input=child_input(
                request, task.id, step.id, task.attempts, tier, target_tier, trigger, failure_code
            ),
            max_attempts=policy.max_child_attempts,
            tool_scope=list(task.tool_scope),  # a child never gets more than its parent
            subject_ref=task.subject_ref,
            conversation_id=task.conversation_id,
            idempotency_key=f"escalate:{task.id}",
            steps=[
                StepCreate(
                    title="escalated work",
                    input={
                        "model": {
                            "model": policy.tier_aliases[target_tier],
                            "prompt": request.objective,
                            "max_turns": policy.child_max_turns,
                            "max_tokens": policy.child_max_tokens,
                        }
                    },
                )
            ],
        )

    @staticmethod
    def _estimate_input_tokens(request: ModelRequest) -> int:
        """A deliberately HIGH estimate (one token per three BYTES, so dense or non-Latin text is
        covered too) of the real prompt: system text, every turn and every tool description."""
        size = len(request.system.encode())
        for turn in request.turns:
            size += len(turn.text.encode()) + sum(len(json.dumps(u.input)) for u in turn.tool_uses)
            if turn.image is not None:  # providers charge by area, not by bytes
                size += turn.image.width * turn.image.height * 3 // 500
        size += sum(len(t.description) + len(json.dumps(t.input_schema)) for t in request.tools)
        return size // 3 + 8

    @staticmethod
    def _denial(denied: BudgetDenied) -> _StopError:
        """The structured stop for a refused reservation. The platform's totals include other
        tenants' activity, so a platform denial reveals no numbers. A call that would fit but for
        reservations still IN FLIGHT is retryable: they settle, so nothing is exhausted."""
        telemetry.count("nexoro.model.budget_exhausted", scope=denied.scope.value)
        if denied.scope is BudgetScope.PLATFORM:
            body: dict[str, Any] = {
                "scope": "platform",
                "requested": denied.requested,
                "resumable": denied.resumable,
            }
        else:
            body = denied.model_dump(mode="json")
        return _StopError(
            "token_budget_exhausted",
            retryable=denied.used + denied.requested <= denied.limit,
            detail=json.dumps(body),
        )

    def _reserve(
        self,
        principal: TenantPrincipal,
        task: Task,
        step: Step,
        worker: str,
        request: ModelRequest,
        turn_no: int,
        key: str,
    ) -> tuple[bool, ModelRequest]:
        """RESERVE before the call: against the platform, tenant and agent budgets, atomically.
        Returns (a reservation is held, the request to send). A denial that leaves room for a
        SMALLER answer shrinks the request's output allowance to fit and asks again; any other
        denial stops the step with the structured reason, and a ledger that cannot answer stops it
        too (retryable): spending is never unmetered. False when no budget applies anywhere."""
        if self._usage is None or task.agent_id is None:
            return False, request
        estimated = self._estimate_input_tokens(request)
        fence = ClaimFence(task_id=task.id, worker=worker, attempt=task.attempts)
        for _ in range(3):  # at most agent, tenant and platform can each ask for a smaller call
            asked = ReservationRequest(
                key=key, task_id=task.id, agent_id=task.agent_id, step_id=step.id,
                attempt=task.attempts, turn=turn_no, platform_limit=self._platform_limit,
                tokens=min(estimated + request.max_tokens, 10**9), ttl_seconds=RESERVATION_TTL,
            )  # fmt: skip
            try:
                result = self._usage.reserve_tokens(principal, asked, fence)
            except StaleClaimError:
                raise
            except Exception:  # noqa: BLE001 - reduced to one fixed, retryable code
                telemetry.count("nexoro.usage.failed", call="reserve_tokens")
                raise _StopError("usage_unavailable", retryable=True) from None
            denied = result.denied
            if denied is not None:
                room = denied.remaining - estimated
                if 1 <= room < request.max_tokens:
                    request = request.model_copy(update={"max_tokens": room})
                    continue
                raise self._denial(denied)
            held = result.reservation
            if held is not None and held.status is not ReservationStatus.RESERVED:
                # a replay of an already-settled hold would let the call run with nothing held
                raise _StopError("usage_unavailable", retryable=True)
            return held is not None, request
        raise _StopError("usage_unavailable", retryable=True)  # pragma: no cover - 3 shrinks max

    def _settle(self, principal: TenantPrincipal, key: str, actual: int | None) -> None:
        """RECONCILE (actual tokens) or RELEASE (``None``): best effort and idempotent. A settlement
        that cannot be written is harmless: the reservation expires by itself and stops counting."""
        assert self._usage is not None  # noqa: S101 - only called with a held reservation
        try:
            if actual is None:
                self._usage.release_reservation(principal, key)
            else:
                self._usage.commit_reservation(principal, key, actual)
        except Exception:  # noqa: BLE001 - the expiry is the safety net
            telemetry.count("nexoro.usage.failed", call="settle_reservation")

    def _ask(
        self,
        principal: TenantPrincipal,
        task: Task,
        step: Step,
        worker: str,
        request: ModelRequest,
        turn_no: int,
    ) -> ModelResponse:
        key = f"call:{task.id}:{task.attempts}:{step.id}:{turn_no}"
        held, request = self._reserve(principal, task, step, worker, request, turn_no, key)
        try:
            response = self._call_provider(task, step, request, turn_no)
        except BaseException:  # the call itself failed or was cancelled: give the tokens back
            if held:
                self._settle(principal, key, None)
            raise
        # A response exists, so the tokens ARE spent: from here the hold is never released. If the
        # ledger write fails the hold keeps counting until it expires (nothing forgets the spend).
        self._record_usage(principal, task, worker, step, request, turn_no, response, strict=held)
        if held:
            self._settle(principal, key, response.usage.input_tokens + response.usage.output_tokens)
        return response

    def _call_provider(
        self, task: Task, step: Step, request: ModelRequest, turn_no: int
    ) -> ModelResponse:
        assert self._model is not None  # noqa: S101 - checked by the caller
        with telemetry.span(
            "nexoro.model.call", task_id=task.id, step_id=step.id, model=request.model, turn=turn_no
        ) as sp:
            try:
                response = self._model.complete(request)
            except ModelError as failed:
                sp.error(failed.code)
                telemetry.count("nexoro.model.calls", outcome="failed", error_code=failed.code)
                raise _StopError(failed.code, retryable=failed.retryable) from None
            except Exception:  # a provider bug never leaks: one fixed code
                sp.error("model_error")
                telemetry.count("nexoro.model.calls", outcome="failed", error_code="model_error")
                raise _StopError("model_error") from None
            sp.set("input_tokens", response.usage.input_tokens)
            sp.set("output_tokens", response.usage.output_tokens)
        telemetry.count("nexoro.model.calls", outcome="succeeded")
        return response

    def _record_usage(
        self,
        principal: TenantPrincipal,
        task: Task,
        worker: str,
        step: Step,
        request: ModelRequest,
        turn_no: int,
        response: ModelResponse,
        *,
        strict: bool,
    ) -> None:
        assert self._model is not None  # noqa: S101 - a response exists
        args = (
            principal, task, worker, step.id, turn_no, response.provider or self._model.name,
            response.model, response.usage.input_tokens, response.usage.output_tokens,
            request.model,
        )  # fmt: skip
        if not strict and self._budget() is None:
            record_quietly(self._usage, "record_model_call", *args)  # accounting is optional here
            return
        assert self._usage is not None  # noqa: S101 - required with a budget or a reservation
        try:  # with a budget, spend that cannot be recorded cannot be allowed to continue
            self._usage.record_model_call(*args)
        except StaleClaimError:
            raise
        except Exception:  # noqa: BLE001 - reduced to one fixed, retryable code
            telemetry.count("nexoro.usage.failed", call="record_model_call")
            raise _StopError("usage_unavailable", retryable=True) from None

    # ------------------------------------------------------------------ ending an attempt

    def _results_from_refs(
        self, principal: TenantPrincipal, refs: Sequence[Mapping[str, Any]]
    ) -> list[ChildResult]:
        """The recorded children of a delegation chain (earlier rounds included), with their real
        results, so a later consolidation or an incomplete outcome never loses finished work."""
        out: list[ChildResult] = []
        for ref in refs:
            kid = self._tasks.get(principal, UUID(ref["child_task_id"]))
            text = next(
                (
                    s.output["text"]
                    for s in reversed(self._tasks.steps(principal, kid.id))
                    if s.output and isinstance(s.output.get("text"), str) and s.output["text"]
                ),
                None,
            )
            marker = kid.input.get("delegation", {})
            policy = self._delegation
            out.append(
                ChildResult(
                    agent=str(ref.get("agent", "a specialist")),
                    title=kid.title,
                    status=kid.status,
                    text=text,
                    error=kid.error_code,
                    child_id=str(kid.id),
                    subtask_id=marker.get("subtask_id"),
                    timed_out=policy is not None and self._timed_out(kid, policy),
                    retry_of=marker.get("retry_of"),
                )
            )
        return out

    def _explain_failed_consolidation(
        self, principal: TenantPrincipal, task: Task, code: str
    ) -> None:
        """A consolidation that cannot produce its answer leaves the user an honest incomplete
        outcome (not only an interim "queued" message): the finished results and the status,
        built in code. Written while this worker holds the claim; idempotent; best effort."""
        state, refs = task.input.get("completeness"), task.input.get("references")
        if (
            self._conversations is None
            or task.conversation_id is None
            or "synthesis_of" not in task.input
            or not isinstance(state, dict)
            or not isinstance(refs, list)
        ):
            return
        try:
            steps = self._tasks.steps(principal, task.id)
            results = self._results_from_refs(principal, refs)
            if steps:
                self._conversations.record_reply(
                    principal, task, steps[0].id, incomplete_message(state, results, code)
                )
        except (
            ConflictError,
            TenantNotFoundError,
            PermissionDeniedError,
            InfrastructureUnavailableError,
            StaleClaimError,
            ValueError,
            KeyError,
        ):
            telemetry.count("nexoro.conversation.failed")

    def _checkpoint(self, principal: TenantPrincipal, task: Task, code: str) -> None:
        """Leave a derived handover so the next attempt (or another worker, or a different model)
        starts from the recorded state. Best effort: the task's own records stay authoritative, so a
        failure here never changes how the attempt ends."""
        if self._handovers is None:
            return
        try:
            self._handovers.checkpoint(principal, task.id, code)
        except (ConflictError, TenantNotFoundError, InfrastructureUnavailableError):
            telemetry.count("nexoro.handover.failed")

    def _end(
        self,
        principal: TenantPrincipal,
        task: Task,
        worker: str,
        code: str,
        retryable: bool,
        run: int,
        context: TaskContext | None,
        detail: str | None = None,
    ) -> RunReport:
        attempt = task.attempts
        if (beat := _BEAT.get()) is not None and beat.lost:
            return RunReport("lost_claim", task.id, attempt, run, context=context)
        self._checkpoint(principal, task, code)
        if not (retryable and task.attempts < task.max_attempts):  # this failure is final
            self._explain_failed_consolidation(principal, task, code)
        try:
            after = self._tasks.fail(
                principal,
                task.id,
                attempt=attempt,
                worker=worker,
                error_code=code,
                error_message=detail or "the task could not be completed",
                retryable=retryable,
            )
        except ConflictError:
            return RunReport("lost_claim", task.id, attempt, run, context=context)
        outcome = "retrying" if after.status is TaskStatus.RETRYING else "failed"
        if outcome == "failed" and self._conversations is not None:
            try:  # best effort: the task's own records stay authoritative
                self._conversations.record_failure(principal, task, code)
            except (ConflictError, TenantNotFoundError, InfrastructureUnavailableError):
                telemetry.count("nexoro.conversation.failed")
        return RunReport(outcome, task.id, attempt, run, code, _millis(after), context)
