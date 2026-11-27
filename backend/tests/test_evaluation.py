# ruff: noqa: E501, F811
"""Evaluation and monitoring (offline): deterministic criteria over Nexoro's own evidence, invalid
and hostile inputs, persistence, tenant isolation, authorization, traces, diagnostics and metrics."""

import threading
from typing import Any
from uuid import uuid4

import pytest
from httpx import Response

from app.connectors import gmail
from app.connectors.models import Execution, ExecutionStatus
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError
from app.evaluation.criteria import CRITERIA, Evidence
from app.evaluation.models import CriterionConfig, CriterionResult, EvaluationRequest, Verdict
from app.evaluation.repository import InMemoryRepository as InMemoryEvaluations
from app.evaluation.service import EvaluationService
from app.monitoring.service import MonitoringService
from app.skills.errors import ConflictError, InvalidReferenceError
from app.tasks.models import ApprovalDecision, ApprovalStatus, TaskStatus
from tests.rbac_support import TENANT_A, TENANT_B
from tests.test_approvals import DRAFT, OWNER2, Approvals
from tests.test_connectors import MEMBER, OWNER, OWNER_B, VIEWER
from tests.test_task_runner import HOOKS, SEARCH, TWO_STEPS, Rig


class Lab:
    def __init__(self, providers: tuple[Any, ...] = ()) -> None:
        HOOKS.clear()
        self.rig = Rig()
        e = self.rig.env
        self.evals = InMemoryEvaluations(e.clock.now)
        e.w.app.state.evaluation_repository = self.evals
        self.service = EvaluationService(self.evals, e.task_repo, e.repo, e.registry, providers)
        self.monitor = MonitoringService(e.task_repo, e.repo, self.evals)
        self.tasks = self.rig.tasks

    def done(self, **kw: Any) -> Any:
        task = self.rig.task(TWO_STEPS(self.rig), **kw)
        assert self.rig.run().outcome == "completed"
        return task

    def evaluate(self, task: Any, who: Any = OWNER, **request: Any) -> Any:
        return self.service.evaluate(who, task.id, EvaluationRequest(**request))

    def tamper(self, task: Any, **changes: Any) -> None:
        repo = self.rig.env.task_repo
        repo._tasks[(TENANT_A, task.id)] = repo._tasks[(TENANT_A, task.id)].model_copy(
            update=changes
        )

    def send(
        self, method: str, path: str, user: str | None, body: object = None, tenant: Any = TENANT_A
    ) -> Response:
        return self.rig.env.send(method, tenant, path, user, body)


@pytest.fixture
def lab() -> Lab:
    return Lab()


def by_name(evaluation: Any) -> dict[str, CriterionResult]:
    return {c.name: c for c in evaluation.criteria}


# ---------------------------------------------------------------------------- correctness


def test_a_clean_completed_task_scores_full_marks_from_nexoros_own_records(lab: Lab) -> None:
    task = lab.done()
    evaluation, created = lab.evaluate(task)
    assert created and (evaluation.verdict, evaluation.score) == (Verdict.PASS, 100)
    assert {c.name for c in evaluation.criteria} == set(CRITERIA)
    assert all(
        c.passed and c.score == 1.0 and c.code == "ok" and c.source == "rule"
        for c in evaluation.criteria
    )
    assert evaluation.metrics == {
        "attempts": 1,
        "steps": 2,
        "tool_calls": 2,
        "tool_failures": 0,
        "approvals": 0,
        "duration_ms": 0,
    }
    assert (evaluation.created_by, evaluation.tenant_id, evaluation.agent_id) == (
        OWNER.user_id,
        TENANT_A,
        lab.rig.agent,
    )


@pytest.mark.parametrize(
    ("tamper", "failing", "code"),
    [
        ("step_output", "output_valid", "invalid_output"),
        ("scope", "tool_usage_correct", "out_of_scope"),
        ("step_open", "steps_completed", "steps_incomplete"),
    ],
)
def test_a_failed_hard_criterion_fails_the_verdict_whatever_the_rest_score(
    lab: Lab, tamper: str, failing: str, code: str
) -> None:
    task = lab.done()
    repo = lab.rig.env.task_repo
    steps = repo._steps[(TENANT_A, task.id)]
    if tamper == "step_output":
        steps[0] = steps[0].model_copy(update={"output": {"result": {"messages": "not a list"}}})
    elif tamper == "scope":
        lab.tamper(task, tool_scope=[SEARCH])  # a tool was used that the task did not declare
    else:
        steps[1] = steps[1].model_copy(update={"status": steps[1].status.__class__.PENDING})
    evaluation, _ = lab.evaluate(task)
    result = by_name(evaluation)[failing]
    assert (result.passed, result.code) == (False, code)
    assert evaluation.verdict is Verdict.FAIL and evaluation.score < 100


def test_policy_denials_errors_and_unapproved_sensitive_actions_are_found_from_the_executors_records(
    lab: Lab,
) -> None:
    task = lab.done()
    e = lab.rig.env
    base = e.repo._executions[0]

    def add(**changes: Any) -> None:
        e.repo._executions.append(Execution(**{**base.model_dump(), "id": uuid4(), **changes}))

    add(status=ExecutionStatus.DENIED, error_code="agent_disabled")
    assert (
        by_name(lab.evaluate(task, profile="strict")[0])["tool_usage_correct"].code
        == "policy_denial"
    )
    e.repo._executions.pop()
    add(status=ExecutionStatus.FAILED, error_code="provider_unavailable")
    soft = by_name(
        lab.evaluate(
            task, profile="custom", criteria=[CriterionConfig(name="no_execution_errors", weight=1)]
        )[0]
    )
    assert (
        soft["no_execution_errors"].code == "tool_errors"
        and 0 < soft["no_execution_errors"].score < 1
    )
    e.repo._executions.pop()
    add(
        tool_id=DRAFT, status=ExecutionStatus.SUCCEEDED, error_code=None
    )  # a sensitive success with no approval
    lab.tamper(task, tool_scope=[SEARCH, "gmail.get_message", DRAFT])
    assert (
        by_name(
            lab.evaluate(
                task,
                profile="custom",
                criteria=[CriterionConfig(name="tool_usage_correct", weight=2, hard=True)],
            )[0]
        )["tool_usage_correct"].code
        == "unapproved_sensitive"
    )


def test_a_sensitive_action_with_its_consumed_approval_passes(lab: Lab) -> None:
    ap = Approvals()
    task = ap.task()
    ap.run(MEMBER)
    ap.tasks.approve(
        OWNER2,
        ap.pending(task.id).id,
        ApprovalDecision(payload_digest=ap.pending(task.id).payload_digest),
    )
    assert ap.run(MEMBER, worker="w2").outcome == "completed"
    e = ap.rig.env
    service = EvaluationService(InMemoryEvaluations(e.clock.now), e.task_repo, e.repo, e.registry)
    evaluation, _ = service.evaluate(OWNER, task.id, EvaluationRequest())
    assert (
        evaluation.verdict is Verdict.PASS
        and by_name(evaluation)["tool_usage_correct"].code == "ok"
    )
    assert (
        evaluation.metrics["approvals"] == 1 and by_name(evaluation)["efficiency"].score == 0.5
    )  # attempt 2 after the pause
    assert {a.status for a in e.task_repo._approvals.values()} == {ApprovalStatus.CONSUMED}


def test_soft_criteria_lower_the_score_without_failing_a_sound_task(lab: Lab) -> None:
    task = lab.done()
    lab.tamper(task, attempts=3)
    evaluation, _ = lab.evaluate(task)
    assert (
        by_name(evaluation)["efficiency"].code == "retried"
        and evaluation.verdict is Verdict.PASS
        and 90 < evaluation.score < 100
    )


def test_profiles_weights_and_threshold_are_configurable_and_recorded(lab: Lab) -> None:
    task = lab.done()
    strict, _ = lab.evaluate(task, profile="strict")
    assert strict.threshold == 100 and all(c.hard for c in strict.criteria)
    custom, created = lab.evaluate(
        task,
        profile="custom",
        criteria=[
            CriterionConfig(name="objective_completed", weight=5, hard=True),
            CriterionConfig(name="efficiency", weight=0),
        ],
        threshold=60,
    )
    assert created and [(c.name, c.weight) for c in custom.criteria] == [
        ("objective_completed", 5),
        ("efficiency", 0),
    ]
    assert custom.config == {
        "criteria": [
            {"name": "objective_completed", "weight": 5, "hard": True},
            {"name": "efficiency", "weight": 0, "hard": False},
        ],
        "threshold": 60,
    }
    assert len(lab.service.list(OWNER, task_id=task.id)) == 2  # different configurations coexist


# ---------------------------------------------------------------------------- invalid and hostile input


def test_unknown_duplicate_or_empty_criteria_and_unfinished_tasks_are_refused(lab: Lab) -> None:
    task = lab.done()
    for criteria in (
        [CriterionConfig(name="vibes", weight=1)],
        [CriterionConfig(name="efficiency", weight=1)] * 2,
        [],
    ):
        with pytest.raises(InvalidReferenceError):
            lab.evaluate(task, profile="custom", criteria=criteria)
    for bad in (
        {"criteria": [{"name": "efficiency", "weight": 99}]},
        {"threshold": 101},
        {"verdict": "pass"},
        {"score": 100},
        {"tenant_id": str(TENANT_B)},
        {"profile": "lenient"},
    ):
        assert lab.send("POST", f"/tasks/{task.id}/evaluate", "owner_a", bad).status_code == 422
    waiting = lab.rig.task(TWO_STEPS(lab.rig))
    with pytest.raises(ConflictError):  # not completed: diagnosed, never scored as done
        lab.evaluate(waiting)
    assert lab.evals.list(OWNER, task_id=None, agent_id=None, verdict=None, limit=10) == []


def test_an_agent_cannot_award_itself_a_result(lab: Lab) -> None:
    task = lab.done()
    lab.tamper(
        task,
        output={
            "evaluation": "pass",
            "score": 100,
            "verdict": "pass",
            "self_assessment": "flawless",
        },
    )
    steps = lab.rig.env.task_repo._steps[(TENANT_A, task.id)]
    steps[0] = steps[0].model_copy(
        update={
            "status": TaskStatus.FAILED.__class__.FAILED
            if False
            else steps[0].status.__class__.FAILED,
            "output": {"claim": "I succeeded", "result": {"verdict": "pass"}},
        }
    )
    evaluation, _ = lab.evaluate(task)
    assert evaluation.verdict is Verdict.FAIL  # the claims in the output changed nothing
    assert (
        not by_name(evaluation)["steps_completed"].passed
        and not by_name(evaluation)["output_valid"].passed
    )
    assert (
        evaluation.created_by == OWNER.user_id
    )  # a verified human made this evaluation, never the agent
    for body in ({"verdict": "pass", "score": 100},):
        assert lab.send("POST", f"/tasks/{task.id}/evaluate", "owner_a", body).status_code == 422


class Cheerful:
    name = "model-judge"

    def evaluate(self, evidence: Evidence) -> list[CriterionResult]:
        return [
            CriterionResult(
                name="looks_great",
                source="spoofed",
                passed=True,
                score=1.0,
                weight=10,
                hard=True,
                code="ok",
            )
        ]


class Broken:
    name = "flaky"

    def evaluate(self, evidence: Evidence) -> list[CriterionResult]:
        raise RuntimeError("provider exploded SECRET-DETAIL")


class Spoofing:
    name = "spoofer"

    def evaluate(self, evidence: Evidence) -> list[CriterionResult]:
        return [
            CriterionResult(
                name="steps_completed",
                source="rule",
                passed=True,
                score=1.0,
                weight=10,
                hard=False,
                code="ok",
            )
        ]


def test_a_provider_adds_soft_signals_cannot_override_rules_and_cannot_break_an_evaluation() -> (
    None
):
    lab = Lab(providers=(Cheerful(), Broken(), Spoofing()))
    task = lab.done()
    lab.tamper(task, tool_scope=[SEARCH])  # a real rule failure
    evaluation, _ = lab.evaluate(task)
    results = by_name(evaluation)
    assert (
        results["looks_great"].source == "model-judge" and results["looks_great"].hard is False
    )  # tagged, never hard
    assert (
        results["provider.flaky"].code == "provider_error" and results["provider.flaky"].weight == 0
    )
    assert (
        "provider.spoofer" in results and results["provider.spoofer"].code == "provider_error"
    )  # reusing a rule's name
    assert (
        evaluation.verdict is Verdict.FAIL and results["tool_usage_correct"].passed is False
    )  # a cheerful judge cannot rescue it
    assert "SECRET-DETAIL" not in evaluation.model_dump_json()
    with pytest.raises(ValueError):  # and a provider cannot even construct an out-of-range result
        CriterionResult(
            name="x", source="p", passed=True, score=7.0, weight=1, hard=False, code="ok"
        )


# ---------------------------------------------------------------------------- persistence, isolation, authorization


def test_results_are_stored_once_per_configuration_and_survive_a_race(lab: Lab) -> None:
    task = lab.done()
    first, created = lab.evaluate(task)
    again, created_again = lab.evaluate(task)
    assert created and not created_again and again.id == first.id and len(lab.evals._rows) == 1
    results: list[Any] = []
    other = lab.done()
    barrier = threading.Barrier(6)

    def go() -> None:
        barrier.wait()
        results.append(lab.evaluate(other))

    threads = [threading.Thread(target=go) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len({e.id for e, _ in results}) == 1 and sum(c for _, c in results) == 1


def test_evaluations_are_tenant_isolated_and_role_checked(lab: Lab) -> None:
    task = lab.done()
    evaluation, _ = lab.evaluate(task)
    with pytest.raises(TenantNotFoundError):
        lab.service.evaluate(OWNER_B, task.id, EvaluationRequest())
    with pytest.raises(TenantNotFoundError):
        lab.service.get(OWNER_B, evaluation.id)
    assert lab.service.list(OWNER_B) == []
    for call in (
        lambda: lab.service.evaluate(VIEWER, task.id, EvaluationRequest()),
        lambda: lab.service.get(VIEWER, evaluation.id),
        lambda: lab.service.list(VIEWER),
    ):
        with pytest.raises(PermissionDeniedError):
            call()
    assert (
        lab.service.evaluate(MEMBER, task.id, EvaluationRequest())[0].id == evaluation.id
    )  # members may


def test_the_evaluation_api_follows_the_conventions(lab: Lab) -> None:
    task = lab.done()
    base = f"/tasks/{task.id}/evaluate"
    assert lab.send("POST", base, None).status_code == 401
    assert lab.send("POST", base, "viewer_a").status_code == 403
    assert lab.send("POST", base, "outsider").status_code == 404
    assert lab.send("POST", base, "viewer_a", None, TENANT_B).status_code == 404
    created = lab.send("POST", base, "member_a")
    assert (
        created.status_code == 201
        and created.json()["verdict"] == "pass"
        and "tenant_id" not in created.json()
    )
    replay = lab.send("POST", base, "owner_a", {"profile": "default"})
    assert replay.status_code == 200 and replay.json()["id"] == created.json()["id"]
    eid = created.json()["id"]
    assert lab.send("GET", f"/evaluations/{eid}", "owner_a").json()["score"] == 100
    assert [
        e["id"]
        for e in lab.send("GET", f"/evaluations?task_id={task.id}&verdict=pass", "owner_a").json()
    ] == [eid]
    assert lab.send("GET", "/evaluations?verdict=fail", "owner_a").json() == []
    assert lab.send("GET", "/evaluations", "viewer_a", None, TENANT_B).json() == []
    assert lab.send("GET", f"/evaluations/{eid}", "viewer_a", None, TENANT_B).status_code == 404
    assert lab.send("GET", "/evaluations/not-a-uuid", "owner_a").status_code == 404
    no_repo = Lab()
    no_repo.rig.env.w.app.state.evaluation_repository = None
    assert no_repo.send("GET", "/evaluations", "owner_a").status_code == 503


# ---------------------------------------------------------------------------- monitoring views


def test_the_trace_is_one_ordered_nested_timeline_of_the_durable_records(lab: Lab) -> None:
    task = lab.done()
    trace = lab.monitor.trace(OWNER, task.id)
    kinds = [s.kind for s in trace.spans]
    assert (
        kinds[0] == "task"
        and kinds.count("attempt") == 1
        and kinds.count("step") == 2
        and kinds.count("tool") == 2
    )
    root = trace.spans[0]
    assert (
        root.parent_id is None
        and root.status == "completed"
        and all(s.parent_id == root.id for s in trace.spans[1:])
    )
    assert [s.started_at for s in trace.spans[1:]] == sorted(s.started_at for s in trace.spans[1:])
    assert {s.tool_id for s in trace.spans if s.kind == "tool"} == {SEARCH, "gmail.get_message"}
    assert (
        "m1" not in trace.model_dump_json() and "is:unread" not in trace.model_dump_json()
    )  # ids and timings only
    assert lab.send("GET", f"/tasks/{task.id}/trace", "member_a").status_code == 200
    assert lab.send("GET", f"/tasks/{task.id}/trace", "viewer_a").status_code == 403
    assert lab.send("GET", f"/tasks/{task.id}/trace", "viewer_a", None, TENANT_B).status_code == 404


def test_the_trace_shows_retries_and_the_approval_wait() -> None:
    ap = Approvals()
    task = ap.task()
    ap.run(MEMBER)
    ap.rig.env.clock.advance(seconds=120)
    ap.tasks.approve(
        OWNER2,
        ap.pending(task.id).id,
        ApprovalDecision(payload_digest=ap.pending(task.id).payload_digest),
    )
    ap.run(MEMBER, worker="w2")
    e = ap.rig.env
    trace = MonitoringService(e.task_repo, e.repo, InMemoryEvaluations()).trace(OWNER, task.id)
    attempts = [s for s in trace.spans if s.kind == "attempt"]
    assert [a.status for a in attempts] == ["awaiting_approval", "completed"]
    [approval] = [s for s in trace.spans if s.kind == "approval"]
    assert (approval.status, approval.duration_ms) == ("consumed", 120_000)


def test_diagnostics_explain_failures_in_fixed_codes(lab: Lab) -> None:
    lab.rig.task(TWO_STEPS(lab.rig))
    lab.rig.env.google.responses[f"{gmail.API}/messages"] = Response(403, text="SECRET-BODY")
    lab.rig.run()
    [failed] = lab.tasks.list_tasks(OWNER)
    d = lab.monitor.diagnostics(OWNER, failed.id)
    assert (d.category, d.error_code, d.attempts, d.status) == (
        "permanent",
        "forbidden",
        1,
        "failed",
    )
    assert (
        d.execution_errors == {"forbidden": 1}
        and d.failing_step_order == 1
        and d.last_error_execution_id is not None
    )
    assert "SECRET-BODY" not in d.model_dump_json()
    lab.rig.env.gmail_ok()  # the outage is over
    ok = lab.done()
    lab.evaluate(ok)
    clean = lab.monitor.diagnostics(OWNER, ok.id)
    assert (clean.category, clean.latest_evaluation_verdict, clean.latest_evaluation_score) == (
        "none",
        "pass",
        100,
    )
    with pytest.raises(TenantNotFoundError):
        lab.monitor.diagnostics(OWNER_B, ok.id)
    with pytest.raises(PermissionDeniedError):
        lab.monitor.diagnostics(VIEWER, ok.id)


def test_the_summary_reports_agent_performance_failures_tools_and_approvals(lab: Lab) -> None:
    good = lab.done()
    lab.evaluate(good)
    lab.rig.env.google.responses[f"{gmail.API}/messages/m1"] = Response(503)
    lab.rig.task(TWO_STEPS(lab.rig))
    lab.rig.run()  # retrying
    lab.rig.task(TWO_STEPS(lab.rig), scope=[SEARCH])
    lab.rig.run(worker="w2")  # failed: outside its scope
    summary = lab.monitor.summary(OWNER)
    assert summary.window_tasks == 3
    assert {s.status: s.count for s in summary.tasks_by_status} == {
        "completed": 1,
        "retrying": 1,
        "failed": 1,
    }
    assert summary.failures_by_code == {"tool_outside_task_scope": 1} and summary.retries == 1
    [agent] = summary.agents
    assert (agent.agent_id, agent.tasks, agent.completed, agent.failed, agent.success_rate) == (
        lab.rig.agent,
        3,
        1,
        1,
        0.5,
    )
    assert (
        agent.evaluations == 1
        and agent.average_score == 100.0
        and agent.pass_rate == 1.0
        and agent.tool_failures >= 1
    )
    tools = {t.tool_id: t for t in summary.tools}
    assert (
        tools[SEARCH].invocations >= 2
        and tools["gmail.get_message"].failed >= 1
        and tools["gmail.get_message"].denied == 1
    )
    assert summary.approvals.by_status == {}
    assert lab.send("GET", "/monitoring/summary?window=2", "owner_a").json()["window_tasks"] == 2
    assert lab.send("GET", "/monitoring/summary?window=0", "owner_a").status_code == 422
    assert lab.send("GET", "/monitoring/summary", "viewer_a").status_code == 403
    assert (
        lab.send("GET", "/monitoring/summary", "viewer_a", None, TENANT_B).json()["window_tasks"]
        == 0
    )


def test_the_summary_counts_approvals_and_their_waiting_time() -> None:
    ap = Approvals()
    task = ap.task()
    ap.run(MEMBER)
    ap.rig.env.clock.advance(seconds=30)
    ap.tasks.reject(
        OWNER2,
        ap.pending(task.id).id,
        ApprovalDecision(payload_digest=ap.pending(task.id).payload_digest),
    )
    e = ap.rig.env
    summary = MonitoringService(e.task_repo, e.repo, InMemoryEvaluations()).summary(OWNER)
    assert (
        summary.approvals.by_status == {"rejected": 1}
        and summary.approvals.average_wait_ms == 30_000
    )
    assert summary.failures_by_code == {"approval_rejected": 1}


def test_a_stored_evaluation_belongs_to_the_verified_callers_tenant_whatever_the_model_says(
    lab: Lab,
) -> None:
    task = lab.done()
    evaluation, _ = lab.evaluate(task)
    forged = evaluation.model_copy(
        update={
            "tenant_id": TENANT_B,
            "created_by": uuid4(),
            "profile": "strict",
            "config_digest": "e" * 64,
        }
    )
    stored = lab.evals.insert(OWNER, forged)
    assert stored.tenant_id == TENANT_A and stored.created_by == OWNER.user_id
    assert lab.evals.get(OWNER_B, stored.id) is None
