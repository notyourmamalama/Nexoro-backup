# ruff: noqa: E501, F811, S608
"""Lead Agent -> specialist delegation, end to end on a REAL PostgreSQL (marker pgreal).

The production composition (``build_runtime``: dispatcher, task runner, sandbox manager, model gateway,
Postgres repositories as the ``nexoro_app`` role under signed tenant contexts) with ONLY the model
provider scripted. Two separate workers: one runs the Lead's task and the consolidation, the other runs
the specialist's child task, so each step is visibly claimed by a different process identity. Nothing is
mocked in the database."""

from typing import Any
from uuid import UUID

import pytest

from app.agents.models import AgentCreate, AgentUpdate
from app.agents.service import AgentService
from app.execution.delegation import DelegationPolicy
from app.execution.intake import submit_task
from app.execution.runtime import build_runtime
from app.llm.contracts import ModelError, ModelRequest, ModelResponse, ToolUse
from app.worker import Worker
from tests.pg_support import Member, principal_of, rows, scalar
from tests.test_delegation import RESULT, Brain, _reply
from tests.test_pg_integration import (  # noqa: F401 - the shared fixtures
    Stack,
    _scripted,
    _worker_env,
    pg_cluster,
    stack,
)

pytestmark = pytest.mark.pgreal

POLICY = DelegationPolicy(tier_aliases={"nano": "nano", "worker": "worker", "boss": "boss"})
LEAD_WORKER, SPECIALIST_WORKER = "it-lead-worker", "it-specialist-worker"


class TenantBrain(Brain):
    """The offline test's scripted model, with each specialist result marked by its tenant so that a leak
    between tenants shows up in the text; ``extra`` is merged into every delegate_task call."""

    def __init__(self) -> None:
        super().__init__()
        self.extra: dict[str, Any] = {}
        self.plan = False  # True: the Lead records a plan (plan_work) and ties its delegation to it

    def complete(self, request: ModelRequest) -> ModelResponse:
        response = super().complete(request)
        if response.text == RESULT:
            return _reply(f"{RESULT} [{request.tenant_id}]")
        if self.plan and any(u.name == "delegate_task" for u in response.tool_uses):
            delegate = next(u for u in response.tool_uses if u.name == "delegate_task")
            plan = ToolUse(
                id="p1",
                name="plan_work",
                input={
                    "objective": "Prepare the launch carousel",
                    "subtasks": [
                        {"id": "s1", "title": "Job 0", "agent_id": delegate.input["agent_id"]}
                    ],
                },
            )
            tied = ToolUse(
                id=delegate.id, name=delegate.name, input={**delegate.input, "subtask_id": "s1"}
            )
            return _reply(response.text, (response.tool_uses[0], plan, tied))
        if self.extra and any(u.name == "delegate_task" for u in response.tool_uses):
            uses = tuple(
                ToolUse(id=u.id, name=u.name, input={**u.input, **self.extra})
                if u.name == "delegate_task"
                else u
                for u in response.tool_uses
            )
            return _reply(response.text, uses)
        return response


class Team:
    """Two tenants, each with a Lead (coordinator, worker tier) and specialists (nano tier)."""

    def __init__(self, stack: Stack) -> None:
        self.stack = stack
        self.a_svc, self.b_svc = stack.member(role="member"), stack.member(role="member")
        self.a_owner, self.b_owner = (
            stack.member(self.a_svc.tenant),
            stack.member(self.b_svc.tenant),
        )
        self.agents = AgentService(stack.agents)
        self.lead_a = self._agent(self.a_owner, "Lead Agent", "worker", coordinator=True)
        self.social_a = self._agent(self.a_owner, "Social Media Agent", "nano")
        self.research_a = self._agent(self.a_owner, "Research Agent", "nano")
        self.lead_b = self._agent(self.b_owner, "Lead Agent", "worker", coordinator=True)
        self.social_b = self._agent(self.b_owner, "Social Media Agent", "nano")

    def _agent(self, who: Member, name: str, tier: Any, coordinator: bool = False) -> UUID:
        body = AgentCreate(
            name=name, instructions=f"You are the {name}.", tier=tier, coordinator=coordinator
        )
        return self.agents.create(principal_of(who), body).id

    def submit(self, who: Member, text: str, scope: list[str] | None = None) -> UUID:
        return submit_task(
            self.stack.tasks, POLICY, principal_of(who), "Launch", text, tool_scope=scope
        ).id


def runtimes(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, brain: Brain, team: Team
) -> tuple[Any, Any]:
    _scripted(monkeypatch, brain)
    env = _worker_env(stack.cluster, [team.a_svc, team.b_svc], [team.a_svc, team.b_svc], {})
    env["NEXORO_WORKER_MAX_RUNS"] = (
        "1"  # one task per tenant per pass: each step is claimed on its own
    )
    return (
        build_runtime(env, stack.cluster.app_engine(), worker=LEAD_WORKER),
        build_runtime(env, stack.cluster.app_engine(), worker=SPECIALIST_WORKER),
    )


def tasks_of(stack: Stack, tenant: UUID) -> list[tuple[Any, ...]]:
    return rows(
        stack.cluster,
        "SELECT id, parent_task_id, agent_id, status, depth, origin, delegated_by_agent_id, input, tool_scope, error_code "
        "FROM nexoro.tasks WHERE tenant_id = %s ORDER BY created_at, id",
        [tenant],
    )


def step_output(stack: Stack, task_id: UUID) -> dict[str, Any]:
    out = scalar(
        stack.cluster,
        "SELECT output FROM nexoro.task_steps WHERE task_id = %s ORDER BY step_order LIMIT 1",
        [task_id],
    )
    assert isinstance(out, dict), (task_id, out)
    return out


def worker_of(stack: Stack, task_id: UUID) -> list[tuple[Any, ...]]:
    return rows(
        stack.cluster,
        "SELECT worker, status FROM nexoro.sandbox_executions WHERE task_id = %s",
        [task_id],
    )


@pytest.mark.parametrize("planned", [True, False])
def test_a_lead_delegates_a_specialist_runs_it_on_another_worker_and_the_lead_consolidates_its_real_result(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, planned: bool
) -> None:
    team = Team(stack)
    brain = TenantBrain()
    brain.plan = planned
    lead_rt, spec_rt = runtimes(stack, monkeypatch, brain, team)
    try:
        lead_a = team.submit(team.a_owner, "Plan a launch carousel")
        lead_b = team.submit(team.b_owner, "Plan a launch carousel")
        lead_worker, specialist_worker = (
            Worker(lead_rt.dispatcher, 0.1),
            Worker(spec_rt.dispatcher, 0.1),
        )
        c = stack.cluster

        # 1-3: the Lead runs (worker 1), identifies the specialist and delegates; the child is only QUEUED
        assert lead_worker.run_once() is True
        for tenant, lead, specialist in (
            (team.a_svc.tenant, lead_a, team.social_a),
            (team.b_svc.tenant, lead_b, team.social_b),
        ):
            [lead_row] = [t for t in tasks_of(stack, tenant) if t[0] == lead]
            assert (
                lead_row[3] == "completed"
                and lead_row[1] is None
                and lead_row[7]["intake"] == "team"
            )
            kids = [t for t in tasks_of(stack, tenant) if t[1] == lead]
            assert len(kids) == 1
            child = kids[0]
            assert (child[2], child[3], child[4], child[5], child[6]) == (
                specialist,
                "queued",
                1,
                "delegation",
                lead_row[2],
            )
            assert worker_of(stack, child[0]) == []  # nothing ran it yet
            delegated = step_output(stack, lead)["delegation"]["children"]
            assert [d["child_task_id"] for d in delegated] == [str(child[0])]

        # 4-6: ANOTHER worker's dispatcher claims the children and executes them; the result is persisted
        assert specialist_worker.run_once() is True
        results: dict[UUID, UUID] = {}
        for tenant, lead in ((team.a_svc.tenant, lead_a), (team.b_svc.tenant, lead_b)):
            child = next(t for t in tasks_of(stack, tenant) if t[1] == lead)
            assert child[3] == "completed" and child[9] is None
            assert (
                step_output(stack, child[0])["text"] == f"{RESULT} [{tenant}]"
            )  # this tenant's own result
            assert worker_of(stack, child[0]) == [(SPECIALIST_WORKER, "completed")]
            results[tenant] = child[0]

        # 7-8: the Lead's worker runs the consolidation task, which holds the ACTUAL specialist results
        assert lead_worker.run_once() is True
        for tenant, lead, other in (
            (team.a_svc.tenant, lead_a, team.b_svc.tenant),
            (team.b_svc.tenant, lead_b, team.a_svc.tenant),
        ):
            synth = [t for t in tasks_of(stack, tenant) if t[7].get("synthesis_of") == str(lead)]
            assert len(synth) == 1 and synth[0][3] == "completed"
            assert synth[0][1] is None and synth[0][2] == (
                team.lead_a if tenant == team.a_svc.tenant else team.lead_b
            )
            out = step_output(stack, synth[0][0])
            assert out["text"].startswith("CONSOLIDATED") and f"{RESULT} [{tenant}]" in out["text"]
            assert f"[{other}]" not in out["text"]  # never the other tenant's result
            if planned:  # every planned subtask was delegated AND finished: complete, established by the engine
                assert out["complete"] is True and out["reasons"] == [], {
                    k: out[k] for k in ("complete", "coverage", "reasons")
                }
            else:  # finished work alone never proves the request was covered: never claimed without a plan
                assert out["complete"] is False and out["coverage"] == "unverified", out["reasons"]
            assert [
                r.get("child_task_id")
                for r in out["references"]
                if isinstance(r, dict) and "child_task_id" in r
            ] in (
                [str(results[tenant])],
                [],
            )
            assert worker_of(stack, synth[0][0]) == [(LEAD_WORKER, "completed")]

        # 9: records and relationships: three completed executions per tenant, tokens by tenant, one link per child
        for tenant, lead in ((team.a_svc.tenant, lead_a), (team.b_svc.tenant, lead_b)):
            ids = [t[0] for t in tasks_of(stack, tenant)]
            assert len(ids) == 3
            assert (
                scalar(
                    c,
                    "SELECT count(*) FROM nexoro.sandbox_executions WHERE tenant_id = %s AND status = 'completed'",
                    [tenant],
                )
                == 3
            )
            assert (
                scalar(
                    c,
                    "SELECT count(DISTINCT task_id) FROM nexoro.usage_records WHERE tenant_id = %s AND category = 'model_input_tokens'",
                    [tenant],
                )
                == 3
            )
            assert (
                scalar(
                    c,
                    "SELECT count(*) FROM nexoro.tasks WHERE tenant_id = %s AND parent_task_id = %s",
                    [tenant, lead],
                )
                == 1
            )
        assert (
            scalar(
                c,
                "SELECT count(*) FROM nexoro.tasks k JOIN nexoro.tasks p ON p.id = k.parent_task_id WHERE k.tenant_id <> p.tenant_id",
            )
            == 0
        )
        # tenant isolation at the provider too: a request for one tenant never carries the other's results
        for request in brain.requests:
            text = " ".join(t.text for t in request.turns) + request.system
            other = (
                team.b_svc.tenant if request.tenant_id == team.a_svc.tenant else team.a_svc.tenant
            )
            assert f"[{other}]" not in text and str(other) not in text, request.tenant_id

        # nothing is left to do and nothing runs twice
        assert lead_worker.run_once() is False and specialist_worker.run_once() is False
        assert (
            scalar(
                c,
                "SELECT count(*) FROM nexoro.tasks WHERE tenant_id = ANY(%s)",
                [[team.a_svc.tenant, team.b_svc.tenant]],
            )
            == 6
        )
    finally:
        lead_rt.close()
        spec_rt.close()


@pytest.mark.parametrize(
    ("case", "code"),
    [
        ("foreign_tenant_agent", "unknown_agent"),
        ("the_lead_itself", "unknown_agent"),
        ("disabled_specialist", "unknown_agent"),
        ("tools_beyond_the_parent", "tool_out_of_scope"),
    ],
)
def test_unauthorised_delegations_are_refused_and_create_no_task(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, case: str, code: str
) -> None:
    team = Team(stack)
    brain = TenantBrain()
    scope: list[str] | None = None
    if case == "foreign_tenant_agent":
        brain.target_id = str(team.social_b)  # tenant B's specialist, named by tenant A's Lead
    elif case == "the_lead_itself":
        brain.target_id = str(team.lead_a)
    elif case == "disabled_specialist":
        team.agents.update(principal_of(team.a_owner), team.social_a, AgentUpdate(enabled=False))
        brain.target_id = str(team.social_a)
    else:
        scope = ["only_this_tool"]
        brain.extra = {"tools": ["a_tool_the_parent_does_not_hold"]}
    lead_rt, spec_rt = runtimes(stack, monkeypatch, brain, team)
    try:
        lead = team.submit(team.a_owner, "Plan a launch carousel", scope)
        foreign = team.submit(team.b_owner, "Plan a launch carousel")  # tenant B is served too
        lead_worker, specialist_worker = (
            Worker(lead_rt.dispatcher, 0.1),
            Worker(spec_rt.dispatcher, 0.1),
        )
        for _ in range(3):
            lead_worker.run_once()
            specialist_worker.run_once()
        a_tasks = tasks_of(stack, team.a_svc.tenant)
        assert [t[0] for t in a_tasks] == [lead], (
            case
        )  # no child, no consolidation: nothing was delegated
        assert a_tasks[0][3] == "completed"  # the Lead answered honestly instead of failing
        denied = step_output(stack, lead).get("escalation_denied")
        # refused by the runner's own check, with its fixed code (the deeper layers would also have said no,
        # but by another route): the exact code pins WHICH layer refused
        assert denied == [code], (case, step_output(stack, lead))
        assert not step_output(stack, lead).get("delegation")
        # tenant B was never touched by A's attempt: its own delegation is the only one in its tenant
        b_tasks = tasks_of(stack, team.b_svc.tenant)
        assert foreign in [t[0] for t in b_tasks] and all(t[1] in (None, foreign) for t in b_tasks)
        assert (
            scalar(
                stack.cluster,
                "SELECT count(*) FROM nexoro.tasks WHERE tenant_id = %s AND (agent_id = ANY(%s))",
                [team.a_svc.tenant, [team.social_b, team.lead_b]],
            )
            == 0
        )
    finally:
        lead_rt.close()
        spec_rt.close()


def test_completion_is_derived_from_the_real_execution_result_a_failed_specialist_is_never_reported_as_done(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    team = Team(stack)
    brain = TenantBrain()
    brain.fail = ModelError("provider_rejected")  # the specialist's model call fails
    lead_rt, spec_rt = runtimes(stack, monkeypatch, brain, team)
    try:
        lead = team.submit(team.a_owner, "Plan a launch carousel")
        lead_worker, specialist_worker = (
            Worker(lead_rt.dispatcher, 0.1),
            Worker(spec_rt.dispatcher, 0.1),
        )
        for _ in range(3):
            lead_worker.run_once()
            specialist_worker.run_once()
        tenant = team.a_svc.tenant
        child = next(t for t in tasks_of(stack, tenant) if t[1] == lead)
        assert child[3] == "failed" and child[9]  # a fixed failure code, from the real run
        synth = [t for t in tasks_of(stack, tenant) if t[7].get("synthesis_of") == str(lead)]
        assert len(synth) == 1 and synth[0][3] == "completed"
        out = step_output(stack, synth[0][0])
        assert (
            out["complete"] is False and out["reasons"]
        )  # computed in code, not on the model's word
        assert (
            "FAILED" in out["text"]
            and "there is no result" in out["text"]
            and RESULT not in out["text"]
        )
        assert worker_of(stack, child[0]) and all(
            w[1] != "completed" for w in worker_of(stack, child[0])
        )
    finally:
        lead_rt.close()
        spec_rt.close()


def test_the_client_sees_progress_and_the_persisted_final_answer_of_a_delegated_task_only_for_its_own_tenant(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError

    team = Team(stack)
    brain = TenantBrain()
    brain.plan = True
    lead_rt, spec_rt = runtimes(stack, monkeypatch, brain, team)
    try:
        lead = team.submit(team.a_owner, "Plan a launch carousel")
        other_lead = team.submit(team.b_owner, "Plan a launch carousel")
        owner, outsider = principal_of(team.a_owner), principal_of(team.b_owner)
        viewer = principal_of(stack.member(team.a_svc.tenant, role="viewer"))
        service = stack.tasks
        lead_worker, specialist_worker = (
            Worker(lead_rt.dispatcher, 0.1),
            Worker(spec_rt.dispatcher, 0.1),
        )

        assert service.progress(owner, lead).phase == "queued"
        assert service.result(owner, lead).state == "pending"

        assert lead_worker.run_once() is True  # the Lead delegated; the specialist has not run
        working = service.progress(owner, lead)
        assert (working.phase, working.mode, working.agent_name) == (
            "working",
            "delegated",
            "Lead Agent",
        )
        assert [(c.agent_name, c.status.value) for c in working.children] == [
            ("Social Media Agent", "queued")
        ]
        assert service.result(owner, lead).state == "pending"

        assert (
            specialist_worker.run_once() is True
        )  # the specialist finished; the Lead has not consolidated
        assert service.progress(owner, lead).phase == "consolidating"
        assert service.result(owner, lead).answer is None

        assert lead_worker.run_once() is True  # the consolidation ran
        done = service.progress(owner, lead)
        assert (done.phase, done.consolidation_status) == ("completed", "completed")
        result = service.result(owner, lead)
        assert (result.state, result.mode, result.complete, result.coverage) == (
            "completed",
            "delegated",
            True,
            result.coverage,
        )
        assert result.answer is not None and result.answer.startswith("CONSOLIDATED")
        assert f"{RESULT} [{team.a_svc.tenant}]" in result.answer
        assert [(c.agent_name, c.status.value, c.text) for c in result.children] == [
            ("Social Media Agent", "completed", f"{RESULT} [{team.a_svc.tenant}]")
        ]
        assert str(team.b_svc.tenant) not in result.model_dump_json()

        # another tenant's task is the same answer as a missing one; a viewer may not read tasks at all
        for read in (service.progress, service.result):
            with pytest.raises(TenantNotFoundError):
                read(outsider, lead)
            with pytest.raises(PermissionDeniedError):
                read(viewer, lead)
        assert (
            service.progress(outsider, other_lead).phase == "completed"
        )  # its own task, its own tenant
    finally:
        lead_rt.close()
        spec_rt.close()
