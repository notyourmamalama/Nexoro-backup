"""Evaluation of a completed task for an authorized tenant principal.

Owners and members evaluate and read (viewers get 403, a missing task and another tenant's task are
the same 404). Only a COMPLETED task is evaluated; the evidence is read from Nexoro's own stores, so
what the agent said about its work is never an input. The stored result belongs to the tenant row of
the verified caller (``created_by`` is that human), and re-evaluating the same way returns it."""

from collections.abc import Sequence
from uuid import UUID, uuid4

from app import telemetry
from app.agents.service import MANAGE_ROLES
from app.connectors.provider import ToolRegistry
from app.connectors.repository import ConnectorRepository
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError, TenantPrincipal
from app.evaluation.criteria import (
    EvaluationProvider,
    Evidence,
    InvalidConfigError,
    aggregate,
    config_digest,
    resolve_config,
    run_criteria,
)
from app.evaluation.models import Evaluation, EvaluationOut, EvaluationRequest, Verdict
from app.evaluation.repository import EvaluationRepository
from app.skills.errors import ConflictError, InvalidReferenceError
from app.tasks.models import TaskStatus
from app.tasks.repository import TaskRepository

EVIDENCE_LIMIT = 200


def evaluation_out(evaluation: Evaluation) -> EvaluationOut:
    return EvaluationOut.model_validate(
        evaluation.model_dump(exclude={"tenant_id", "config_digest"})
    )


class EvaluationService:
    def __init__(
        self,
        evaluations: EvaluationRepository,
        tasks: TaskRepository,
        connectors: ConnectorRepository,
        registry: ToolRegistry,
        providers: Sequence[EvaluationProvider] = (),
    ) -> None:
        self._evaluations = evaluations
        self._tasks = tasks
        self._connectors = connectors
        self._registry = registry
        self._providers = tuple(providers)

    @staticmethod
    def _require_manage(principal: TenantPrincipal) -> None:
        if principal.tenant.role not in MANAGE_ROLES:
            raise PermissionDeniedError

    def evaluate(
        self, principal: TenantPrincipal, task_id: UUID, request: EvaluationRequest
    ) -> tuple[Evaluation, bool]:
        """The evaluation and whether this call created it."""
        self._require_manage(principal)
        task = self._tasks.get_task(principal, task_id)
        if task is None:
            raise TenantNotFoundError
        if task.status is not TaskStatus.COMPLETED:
            raise ConflictError  # failed or unfinished tasks are diagnosed, not scored as done
        try:
            configs, threshold = resolve_config(request)
        except InvalidConfigError:
            raise InvalidReferenceError from None
        digest = config_digest(configs, threshold)
        existing = self._evaluations.find(principal, task_id, request.profile, digest)
        if existing is not None:
            return existing, False
        executions = self._connectors.list_executions(
            principal,
            tool_id=None,
            agent_id=None,
            task_id=task_id,
            connection_id=None,
            limit=EVIDENCE_LIMIT,
        )
        evidence = Evidence(
            task=task,
            steps=self._tasks.list_steps(principal, task_id),
            executions=executions,
            approvals=self._tasks.list_approvals(
                principal, status=None, task_id=task_id, limit=EVIDENCE_LIMIT
            ),
            tools={t.id: t for t in self._registry.tools()},
        )
        results = run_criteria(evidence, configs, self._providers)
        score, verdict = aggregate(results, threshold)
        duration = (
            int((task.completed_at - task.started_at).total_seconds() * 1000)
            if task.started_at and task.completed_at
            else 0
        )
        metrics = {
            "attempts": task.attempts,
            "steps": len(evidence.steps),
            "tool_calls": len(executions),
            "tool_failures": sum(1 for e in executions if e.status.value == "failed"),
            "approvals": len(evidence.approvals),
            "duration_ms": duration,
        }
        new = Evaluation(
            id=uuid4(),
            tenant_id=principal.tenant.tenant_id,
            task_id=task_id,
            agent_id=task.agent_id,
            profile=request.profile,
            config_digest=digest,
            threshold=threshold,
            verdict=verdict,
            score=score,
            criteria=results,
            config={
                "criteria": [{"name": c.name, "weight": c.weight, "hard": c.hard} for c in configs],
                "threshold": threshold,
            },
            metrics=metrics,
            created_by=principal.user_id,
            created_at=task.created_at,  # replaced by the store's clock
        )
        try:
            stored = self._evaluations.insert(principal, new)
        except ConflictError:  # a parallel request stored it first
            raced = self._evaluations.find(principal, task_id, request.profile, digest)
            if raced is None:
                raise
            return raced, False
        telemetry.count("nexoro.evaluations", verdict=stored.verdict, profile=stored.profile)
        telemetry.log(
            "evaluation.stored",
            tenant_id=principal.tenant.tenant_id,
            task_id=task_id,
            agent_id=task.agent_id,
            verdict=stored.verdict,
            profile=stored.profile,
        )
        return stored, True

    def get(self, principal: TenantPrincipal, evaluation_id: UUID) -> Evaluation:
        self._require_manage(principal)
        found = self._evaluations.get(principal, evaluation_id)
        if found is None:
            raise TenantNotFoundError
        return found

    def list(
        self,
        principal: TenantPrincipal,
        *,
        task_id: UUID | None = None,
        agent_id: UUID | None = None,
        verdict: Verdict | None = None,
        limit: int = 50,
    ) -> list[Evaluation]:
        self._require_manage(principal)
        return self._evaluations.list(
            principal, task_id=task_id, agent_id=agent_id, verdict=verdict, limit=limit
        )
