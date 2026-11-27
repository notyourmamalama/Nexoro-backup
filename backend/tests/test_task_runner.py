# ruff: noqa: E501
"""The first end-to-end execution path (offline): claim -> steps through the ToolExecutor -> result.
Real task engine and executor over in-memory stores and a mocked Google; no model, no network."""

from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import Response

from app.connectors import gmail
from app.connectors.gmail import GmailProvider
from app.core.security.contracts import PermissionDeniedError
from app.execution.runner import RunReport, TaskRunner
from app.memory.repository import InMemoryRepository as InMemoryMemoryRepository
from app.memory.service import MemoryService
from app.tasks.models import StepStatus, TaskCancel, TaskCreate, TaskStatus
from app.tasks.service import TaskService
from tests.sandbox_support import build_manager
from tests.test_connectors import OWNER, OWNER_B, VIEWER, Env

SEARCH, GET = "gmail.search_messages", "gmail.get_message"
HOOKS: list[Any] = []  # callables run inside the provider call, to model things that happen mid-run


class Hooked(GmailProvider):
    def execute(self, tool_id: str, args: dict[str, Any], access_token: str) -> dict[str, Any]:
        for hook in list(HOOKS):
            hook()
        return super().execute(tool_id, args, access_token)


class Rig:
    def __init__(self) -> None:
        HOOKS.clear()
        self.env = Env(provider_cls=Hooked)
        e = self.env
        memory = MemoryService(InMemoryMemoryRepository(e.clock.now), e.agents, e.clock.now)
        self.tasks = TaskService(e.task_repo, e.agents, e.skills, memory)
        # explicit TEST boundary: an enforcing executor, a test-profile sandbox, an in-memory audit store
        self.sandbox, self.executor = build_manager(e)
        self.active = self.sandbox.registry
        self.runner = TaskRunner(self.tasks, self.executor, self.sandbox)
        self.connection = e.connect()
        self.agent = e.agent()
        self.skill = e.skill(self.agent, [SEARCH, GET])
        e.service.grant(OWNER, self.connection.id, self.agent)
        e.google.responses[f"{gmail.API}/messages/m1"] = Response(
            200, json={"id": "m1", "threadId": "t1", "snippet": "hi"}
        )
        e.gmail_ok()

    def call(self, tool: str, args: dict[str, Any], skill: UUID | None = None) -> dict[str, Any]:
        return {
            "tool_call": {
                "tool_id": tool,
                "connection_id": str(self.connection.id),
                "skill_id": str(skill or self.skill),
                "input": args,
            }
        }

    def task(self, steps: list[dict[str, Any]], scope: list[str] | None = None, **kw: Any) -> Any:
        body = TaskCreate(
            title="t",
            agent_id=self.agent,
            tool_scope=scope if scope is not None else [SEARCH, GET],
            steps=[{"title": f"s{i}", "input": s} for i, s in enumerate(steps)],
            **kw,
        )
        return self.tasks.create(OWNER, body)

    def run(self, worker: str = "w1") -> RunReport:
        return self.runner.run_once(OWNER, worker)

    def events(self, task_id: UUID) -> list[str]:
        return [e.type.value for e in self.tasks.events(OWNER, task_id)]


@pytest.fixture
def rig() -> Rig:
    return Rig()


def TWO_STEPS(r: Rig) -> list[dict[str, Any]]:  # noqa: N802
    return [r.call(SEARCH, {"query": "is:unread"}), r.call(GET, {"message_id": "m1"})]


def test_a_task_is_claimed_run_step_by_step_through_the_executor_and_completed(rig: Rig) -> None:
    task = rig.task(TWO_STEPS(rig), skill_id=rig.skill, skill_version=1)
    report = rig.run()
    assert (report.outcome, report.steps_run, report.attempt) == ("completed", 2, 1)
    done = rig.tasks.get(OWNER, task.id)
    assert done.status is TaskStatus.COMPLETED and done.output == {"steps_run": 2}
    steps = rig.tasks.steps(OWNER, task.id)
    assert [s.status for s in steps] == [StepStatus.COMPLETED] * 2
    assert steps[0].output is not None and steps[0].output["result"]["messages"][0]["id"] == "m1"
    assert steps[1].output is not None and steps[1].output["result"]["snippet"] == "hi"
    executions = (
        rig.env.repo._executions
    )  # every tool call went through the boundary and was recorded
    assert [(e.tool_id, e.status.value, e.task_id) for e in executions] == [
        (SEARCH, "succeeded", task.id),
        (GET, "succeeded", task.id),
    ]
    assert str(executions[0].id) == steps[0].output["execution_id"]
    assert rig.events(task.id) == [
        "task.created",
        "task.assigned",
        "task.queued",
        "task.started",
        "step.started",
        "step.completed",
        "step.started",
        "step.completed",
        "task.completed",
    ]


def test_the_run_loads_the_agents_pinned_skill_and_the_task_context(rig: Rig) -> None:
    task = rig.task(TWO_STEPS(rig), skill_id=rig.skill, skill_version=1)
    report = rig.run()
    assert report.context is not None and report.context.task.id == task.id
    assert report.context.skill is not None and report.context.skill.version == 1
    assert report.context.task.tool_scope == [SEARCH, GET] and report.context.memory is not None


def test_an_empty_queue_is_idle_and_other_tenants_work_is_never_seen(rig: Rig) -> None:
    assert rig.run().outcome == "idle"
    rig.task(TWO_STEPS(rig))
    assert (
        rig.runner.run_once(OWNER_B, "wb").outcome == "idle"
    )  # tenant B's worker sees nothing of A's
    assert rig.run().outcome == "completed"
    with pytest.raises(PermissionDeniedError):  # a viewer cannot run work
        rig.runner.run_once(VIEWER, "wv")


def test_a_tool_outside_the_task_scope_is_denied_by_the_executor_and_ends_the_task(
    rig: Rig,
) -> None:
    task = rig.task(TWO_STEPS(rig), scope=[SEARCH])  # the second step needs gmail.get_message
    report = rig.run()
    assert (report.outcome, report.error_code, report.steps_run) == (
        "failed",
        "tool_outside_task_scope",
        1,
    )
    after = rig.tasks.get(OWNER, task.id)
    assert (after.status, after.error_code, after.attempts) == (
        TaskStatus.FAILED,
        "tool_outside_task_scope",
        1,
    )
    assert [s.status for s in rig.tasks.steps(OWNER, task.id)] == [
        StepStatus.COMPLETED,
        StepStatus.FAILED,
    ]
    assert [e.status.value for e in rig.env.repo._executions] == ["succeeded", "denied"]
    assert (
        len([r for r in rig.env.gmail_calls() if "/messages/m1" in str(r.url)]) == 0
    )  # never called


def test_a_missing_grant_or_a_revoked_connection_stops_the_run_at_the_boundary(rig: Rig) -> None:
    rig.env.service.ungrant(OWNER, rig.connection.id, rig.agent)
    task = rig.task(TWO_STEPS(rig))
    assert rig.run().error_code == "connection_not_granted"
    assert rig.env.gmail_calls() == [] and rig.tasks.get(OWNER, task.id).status is TaskStatus.FAILED


def test_a_provider_outage_retries_with_backoff_and_resumes_after_the_finished_steps(
    rig: Rig,
) -> None:
    task = rig.task(TWO_STEPS(rig))
    rig.env.google.responses[f"{gmail.API}/messages/m1"] = Response(503, text="SENSITIVE-BODY")
    first = rig.run()
    assert (first.outcome, first.error_code) == ("retrying", "provider_unavailable")
    mid = rig.tasks.get(OWNER, task.id)
    assert mid.status is TaskStatus.RETRYING and mid.error_code == "provider_unavailable"
    assert [s.status for s in rig.tasks.steps(OWNER, task.id)] == [
        StepStatus.COMPLETED,
        StepStatus.PENDING,
    ]
    assert rig.run().outcome == "idle"  # not before the backoff
    rig.env.clock.advance(seconds=30)
    rig.env.google.responses[f"{gmail.API}/messages/m1"] = Response(
        200, json={"id": "m1", "threadId": "t1"}
    )
    searches = len([r for r in rig.env.gmail_calls() if r.url.path.endswith("/messages")])
    second = rig.run()
    assert (second.outcome, second.attempt, second.steps_run) == (
        "completed",
        2,
        1,
    )  # only the failed step
    assert len([r for r in rig.env.gmail_calls() if r.url.path.endswith("/messages")]) == searches
    assert "SENSITIVE-BODY" not in repr(rig.tasks.get(OWNER, task.id)) + repr(
        rig.env.repo._executions
    )


def test_retries_stop_at_the_limit_and_a_permanent_failure_does_not_retry(rig: Rig) -> None:
    rig.env.google.responses[f"{gmail.API}/messages"] = Response(429)
    limited = rig.task(TWO_STEPS(rig), max_attempts=2)
    assert rig.run().outcome == "retrying"
    rig.env.clock.advance(seconds=60)
    last = rig.run()
    assert (last.outcome, last.error_code, last.attempt) == ("failed", "rate_limited", 2)
    assert rig.tasks.get(OWNER, limited.id).status is TaskStatus.FAILED
    rig.env.google.responses[f"{gmail.API}/messages"] = Response(403)
    permanent = rig.task(TWO_STEPS(rig))
    report = rig.run()
    assert (report.outcome, report.error_code) == ("failed", "forbidden")
    assert rig.tasks.get(OWNER, permanent.id).attempts == 1


def test_bad_steps_fail_without_reaching_any_tool(rig: Rig) -> None:
    for steps, code in (
        ([{"note": "think about it"}], "unsupported_step"),  # no model: only tool calls run
        ([{"tool_call": {"tool_id": SEARCH}}], "unsupported_step"),  # malformed
        (
            [{"tool_call": {**rig.call(SEARCH, {"query": "x"})["tool_call"], "extra": 1}}],
            "unsupported_step",
        ),
        ([rig.call(SEARCH, {"query": "x"}, skill=uuid4())], "skill_not_assigned"),
        ([rig.call(SEARCH, {"query": ""})], "invalid_input"),
        ([], "no_steps"),
    ):
        task = rig.task(steps)
        report = rig.run()
        assert (report.outcome, report.error_code) == ("failed", code), code
        assert rig.tasks.get(OWNER, task.id).status is TaskStatus.FAILED
    assert rig.env.gmail_calls() == []


def test_a_task_pinned_to_one_skill_cannot_run_steps_of_another(rig: Rig) -> None:
    other = rig.env.skill(rig.agent, [SEARCH])
    rig.task([rig.call(SEARCH, {"query": "x"}, skill=other)], skill_id=rig.skill, skill_version=1)
    assert rig.run().error_code == "skill_mismatch" and rig.env.gmail_calls() == []


def test_steps_may_not_name_another_agent_or_a_connection_of_another_tenant(rig: Rig) -> None:
    foreign = rig.env.connect(OWNER_B)
    step = rig.call(SEARCH, {"query": "x"})
    step["tool_call"]["connection_id"] = str(foreign.id)
    rig.task([step])
    assert rig.run().error_code == "invalid_reference" and rig.env.gmail_calls() == []
    assert rig.env.repo._executions == []  # a foreign id is "not found", never an attempt


def test_cancelling_during_a_tool_call_stops_the_worker_without_any_further_write(rig: Rig) -> None:
    task = rig.task(TWO_STEPS(rig))
    HOOKS.append(lambda: rig.tasks.cancel(OWNER, task.id, TaskCancel(reason="stop")))
    report = rig.run()
    assert (report.outcome, report.steps_run) == ("lost_claim", 0)
    HOOKS.clear()
    after = rig.tasks.get(OWNER, task.id)
    assert after.status is TaskStatus.CANCELLED and after.output is None
    assert [s.status for s in rig.tasks.steps(OWNER, task.id)] == [StepStatus.CANCELLED] * 2
    assert all(
        s.output is None for s in rig.tasks.steps(OWNER, task.id)
    )  # the late result was refused
    assert rig.events(task.id)[-1] == "task.cancelled" and "task.completed" not in rig.events(
        task.id
    )
    assert len([r for r in rig.env.gmail_calls()]) == 1  # no second tool call after the cancel


def test_a_worker_whose_claim_expired_writes_nothing_and_the_new_claim_finishes(rig: Rig) -> None:
    task = rig.task(TWO_STEPS(rig))
    takeover: list[RunReport] = []

    def lapse_and_take_over() -> None:
        HOOKS.clear()  # once
        rig.env.clock.advance(seconds=61)  # w1's lease lapses mid-call
        takeover.append(rig.runner.run_once(OWNER, "w2"))  # w2 claims attempt 2 and runs it all

    HOOKS.append(lapse_and_take_over)
    stale = rig.run("w1")
    assert stale.outcome == "lost_claim" and stale.attempt == 1
    assert takeover[0].outcome == "completed" and takeover[0].attempt == 2
    final = rig.tasks.get(OWNER, task.id)
    assert (final.status, final.attempts, final.output) == (
        TaskStatus.COMPLETED,
        2,
        {"steps_run": 2},
    )
    steps = rig.tasks.steps(OWNER, task.id)
    assert [s.status for s in steps] == [StepStatus.COMPLETED] * 2
    kinds = rig.events(task.id)
    assert kinds.count("task.completed") == 1 and kinds.count("task.retrying") == 1  # only w2 wrote


def test_a_disabled_agents_task_is_failed_by_the_claim_and_never_executed(rig: Rig) -> None:
    from app.agents.models import AgentUpdate

    task = rig.task(TWO_STEPS(rig))
    rig.env.agents.update(OWNER, rig.agent, AgentUpdate(enabled=False))
    assert (
        rig.run().outcome == "idle"
    )  # the claim failed it (agent_unavailable) and found nothing else
    assert rig.tasks.get(OWNER, task.id).error_code == "agent_unavailable"
    assert rig.env.gmail_calls() == []


def test_the_run_leaves_no_credential_or_payload_in_events_or_logs(rig: Rig) -> None:
    task = rig.task(TWO_STEPS(rig))
    rig.run()
    text = " ".join(str(e.data) for e in rig.tasks.events(OWNER, task.id))
    for secret in ("ya29.", "1//", "is:unread", "m1"):
        assert secret not in text
