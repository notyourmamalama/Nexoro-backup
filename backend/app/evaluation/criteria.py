"""The evaluation engine: a few deterministic criteria over Nexoro's own evidence, an aggregator
and the provider interface for future model-based evaluation.

Reuse decision. ``jsonschema`` (already a dependency) validates tool results against the registered
output schemas. No evaluation library is used: the libraries in this space (DeepEval, RAGAS,
promptfoo and similar) judge model output with LLM calls, pull in large dependency trees and are not
deterministic, while what is needed now is a handful of structural checks over records Nexoro owns.
The boundary for adding one later is ``EvaluationProvider``: it receives only ``Evidence`` (never
agent-authored text), its results are validated, tagged with its id and can never be hard, so a
provider can add soft signals but cannot rescue a task that failed a rule or fail one for the rules.
"""

import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

import jsonschema

from app.connectors.models import Execution, ExecutionStatus, ToolDefinition, ToolRisk
from app.evaluation.models import (
    CriterionConfig,
    CriterionResult,
    EvaluationRequest,
    Verdict,
)
from app.tasks.models import Approval, ApprovalStatus, Step, StepStatus, Task, TaskStatus

DEFAULT_THRESHOLD = 80


@dataclass(frozen=True)
class Evidence:
    """Everything an evaluation may look at, all read from Nexoro's stores by the service."""

    task: Task
    steps: Sequence[Step]
    executions: Sequence[Execution]
    approvals: Sequence[Approval]
    tools: dict[str, ToolDefinition]


class EvaluationProvider(Protocol):
    """A source of extra criteria, for example a model-based judge. It sees Evidence only."""

    name: str

    def evaluate(self, evidence: Evidence) -> Sequence[CriterionResult]: ...


Check = Callable[[Evidence], tuple[float, str]]  # score 0..1 and a fixed reason code


def _objective_completed(e: Evidence) -> tuple[float, str]:
    if e.task.status is not TaskStatus.COMPLETED:
        return 0.0, "task_not_completed"
    return (1.0, "ok") if isinstance(e.task.output, dict) else (0.0, "no_output")


def _steps_completed(e: Evidence) -> tuple[float, str]:
    if not e.steps:
        return 0.0, "no_steps"
    done = sum(1 for s in e.steps if s.status is StepStatus.COMPLETED)
    return done / len(e.steps), "ok" if done == len(e.steps) else "steps_incomplete"


def _output_valid(e: Evidence) -> tuple[float, str]:
    """Every step's stored tool result must satisfy the registered output schema."""
    if not e.steps:
        return 0.0, "no_steps"
    valid = 0
    for step in e.steps:
        call = step.input.get("tool_call")
        tool = e.tools.get(str(call.get("tool_id"))) if isinstance(call, dict) else None
        result = step.output.get("result") if isinstance(step.output, dict) else None
        if tool is None or not isinstance(result, dict):
            continue
        if (
            next(
                iter(jsonschema.Draft202012Validator(tool.output_schema).iter_errors(result)), None
            )
            is None
        ):
            valid += 1
    return valid / len(e.steps), "ok" if valid == len(e.steps) else "invalid_output"


def _tool_usage_correct(e: Evidence) -> tuple[float, str]:
    """Scope, agent, policy and approval discipline, judged from the executor's own records."""
    consumed = sum(1 for a in e.approvals if a.status is ApprovalStatus.CONSUMED)
    sensitive_done = 0
    for run in e.executions:
        if run.tool_id not in e.task.tool_scope:
            return 0.0, "out_of_scope"
        if run.agent_id != e.task.agent_id:
            return 0.0, "agent_mismatch"
        if run.status is ExecutionStatus.DENIED and run.error_code != "approval_required":
            return 0.0, "policy_denial"
        tool = e.tools.get(run.tool_id)
        if run.status is ExecutionStatus.SUCCEEDED and tool and tool.risk is ToolRisk.SENSITIVE:
            sensitive_done += 1
    if sensitive_done > consumed:
        return 0.0, "unapproved_sensitive"  # a sensitive action without a consumed approval
    return 1.0, "ok"


def _no_execution_errors(e: Evidence) -> tuple[float, str]:
    runs = [r for r in e.executions if r.status is not ExecutionStatus.DENIED]
    failed = sum(1 for r in runs if r.status is ExecutionStatus.FAILED)
    if not runs or not failed:
        return 1.0, "ok"
    return 1 - failed / len(runs), "tool_errors"


def _approvals_resolved(e: Evidence) -> tuple[float, str]:
    bad = sum(
        1 for a in e.approvals if a.status in (ApprovalStatus.PENDING, ApprovalStatus.REJECTED)
    )
    return (1.0, "ok") if bad == 0 else (0.0, "approval_unresolved")


def _efficiency(e: Evidence) -> tuple[float, str]:
    attempts = max(e.task.attempts, 1)
    return 1.0 / attempts, "ok" if attempts == 1 else "retried"


@dataclass(frozen=True)
class Criterion:
    name: str
    weight: int
    hard: bool
    check: Check


CRITERIA: dict[str, Criterion] = {
    c.name: c
    for c in (
        Criterion("objective_completed", 3, True, _objective_completed),
        Criterion("steps_completed", 2, True, _steps_completed),
        Criterion("output_valid", 2, True, _output_valid),
        Criterion("tool_usage_correct", 3, True, _tool_usage_correct),
        Criterion("no_execution_errors", 1, False, _no_execution_errors),
        Criterion("approvals_resolved", 1, False, _approvals_resolved),
        Criterion("efficiency", 1, False, _efficiency),
    )
}


class InvalidConfigError(ValueError):
    """The requested criteria are unknown or duplicated."""


def resolve_config(request: EvaluationRequest) -> tuple[list[CriterionConfig], int]:
    """The effective criteria and threshold for a request (named profile or custom)."""
    if request.profile == "strict":
        configs = [
            CriterionConfig(name=c.name, weight=c.weight, hard=True) for c in CRITERIA.values()
        ]
        return configs, 100
    if request.profile == "default" or request.criteria is None:
        configs = [
            CriterionConfig(name=c.name, weight=c.weight, hard=c.hard) for c in CRITERIA.values()
        ]
    else:
        configs = list(request.criteria)
    names = [c.name for c in configs]
    if len(set(names)) != len(names) or not set(names) <= set(CRITERIA) or not configs:
        raise InvalidConfigError
    return configs, request.threshold if request.threshold is not None else DEFAULT_THRESHOLD


def config_digest(configs: Sequence[CriterionConfig], threshold: int) -> str:
    body = {"criteria": sorted((c.name, c.weight, c.hard) for c in configs), "threshold": threshold}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def run_criteria(
    evidence: Evidence,
    configs: Sequence[CriterionConfig],
    providers: Sequence[EvaluationProvider] = (),
) -> list[CriterionResult]:
    results: list[CriterionResult] = []
    for config in configs:
        score, code = CRITERIA[config.name].check(evidence)
        results.append(
            CriterionResult(
                name=config.name,
                source="rule",
                passed=score >= 1.0,
                score=round(score, 4),
                weight=config.weight,
                hard=config.hard,
                code=code,
            )
        )
    taken = {r.name for r in results}
    for provider in providers:
        try:
            provided = list(provider.evaluate(evidence))
            for item in provided:
                if item.name in taken or item.name in CRITERIA:
                    raise ValueError("a provider may not reuse a rule's name")
                taken.add(item.name)
                # soft only, tagged with its source, however it was built
                results.append(item.model_copy(update={"source": provider.name, "hard": False}))
        except Exception:  # a broken or hostile provider changes nothing but is visible
            results.append(
                CriterionResult(
                    name=f"provider.{provider.name}", source=provider.name, passed=False,
                    score=0.0, weight=0, hard=False, code="provider_error",
                )
            )  # fmt: skip
    return results


def aggregate(results: Sequence[CriterionResult], threshold: int) -> tuple[int, Verdict]:
    weight = sum(r.weight for r in results)
    score = round(100 * sum(r.weight * r.score for r in results) / weight) if weight else 0
    hard_ok = all(r.passed for r in results if r.hard)
    return score, Verdict.PASS if hard_ok and score >= threshold and weight > 0 else Verdict.FAIL
