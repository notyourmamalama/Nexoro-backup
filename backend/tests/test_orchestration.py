# ruff: noqa: E501
"""Lead Agent orchestration: structured plans, dependency waves, reassessment after failures, worker
deadlines, completeness computed in code, and tier-aware delegation. The REAL runner, task service
and an in-memory test world; only the model provider is scripted. No network."""

import dataclasses
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.agents.models import AgentUpdate, AgentVersionCreate
from app.execution.delegation import (
    ChildResult,
    PlanRequest,
    check_plan,
    completeness,
    completion_note,
    roster_text,
)
from app.llm.contracts import ModelError, ModelRequest, ModelResponse, ToolUse
from app.tasks.models import Task, TaskStatus
from tests.orchestration_world import OrchestrationWorld
from tests.test_delegation import _reply as reply
from tests.test_delegation import agent_messages, chat, children_of, drain, world_with

OTHER = "00000000-0000-4000-8000-00000000beef"


def use(name: str, **args: Any) -> ToolUse:
    return ToolUse(id=f"{name}-{uuid4().hex[:6]}", name=name, input=args)


class Ops:
    """A scripted model: ``lead`` answers the Lead's first turn, ``reassess`` a reassessment round,
    a specialist returns a result (or fails when its prompt holds a ``fail_on`` text), and a final
    consolidation echoes what it was given."""

    name = "ops"

    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []
        self.fail_on: set[str] = set()
        self.fail_final = False
        self.lead: Callable[[Ops, ModelRequest], ModelResponse] = lambda o, r: reply(
            "nothing to do"
        )
        self.reassess: Callable[[Ops, ModelRequest, str], ModelResponse | None] = lambda o, r, p: (
            None
        )
        self.follow_up: Callable[[Ops, ModelRequest], ModelResponse] | None = (
            None  # the Lead's later turns
        )

    @staticmethod
    def roster(request: ModelRequest) -> dict[str, str]:
        return dict(re.findall(r"- (.+?) \(id ([0-9a-f-]{36})", request.system))

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        prompt = request.turns[0].text
        tools = {t.name for t in request.tools}
        if prompt.startswith("Work you delegated has finished"):
            if "delegate_task" in tools:
                out = self.reassess(self, request, prompt)
                if out is not None:
                    return out
            if self.fail_final and "delegate_task" not in tools:
                raise ModelError("provider_rejected")  # the final consolidation fails
            return reply("FINAL\n" + prompt)
        if "delegate_task" in tools:
            if len(request.turns) > 1:
                return self.follow_up(self, request) if self.follow_up else reply("done")
            return self.lead(self, request)
        if any(token in prompt for token in self.fail_on):
            raise ModelError("provider_rejected")
        return reply(f"RESULT[{prompt.splitlines()[0]}]")


def setup(monkeypatch: pytest.MonkeyPatch, brain: Ops) -> tuple[OrchestrationWorld, Any, UUID]:
    world = world_with(monkeypatch, brain)  # type: ignore[arg-type]
    principal, cid = chat(world)
    return world, principal, cid


def run(world: OrchestrationWorld, principal: Any, passes: int = 80) -> None:
    drain(world, principal, passes)


def synth_of(world: OrchestrationWorld, principal: Any, parent: UUID) -> Task:
    [found] = [
        t
        for t in world.tasks.list_tasks(principal, limit=200)
        if t.input.get("synthesis_of") == str(parent)
    ]
    return found


def step_output(world: OrchestrationWorld, principal: Any, task: Task) -> dict[str, Any]:
    outs = [s.output for s in world.tasks.steps(principal, task.id) if s.output]
    return outs[-1]


def plan_of(a: str, b: str) -> ToolUse:
    return use(
        "plan_work",
        objective="Launch plan",
        constraints=["budget under 500", "no weekend posts"],
        subtasks=[
            {"id": "s1", "title": "Draft posts", "agent_id": a},
            {"id": "s2", "title": "Check the market", "agent_id": b, "depends_on": ["s1"]},
        ],
    )


# ------------------------------------------------------------------ the plan itself


def test_a_plan_is_validated_in_code() -> None:
    a, b = str(UUID(int=1)), str(UUID(int=2))

    def plan(*subtasks: dict[str, Any]) -> PlanRequest:
        return PlanRequest.model_validate({"objective": "o", "subtasks": list(subtasks)})

    ok = check_plan(
        plan(
            {"id": "x", "title": "t", "agent_id": a},
            {"id": "y", "title": "u", "agent_id": b, "depends_on": ["x"]},
        ),
        {a, b},
        5,
    )
    assert isinstance(ok, dict) and [s["id"] for s in ok["subtasks"]] == ["x", "y"]
    assert (
        check_plan(plan({"id": "x", "title": "t", "agent_id": a}), {b}, 5) == "unknown_agent"
    )  # not on the roster
    assert (
        check_plan(
            plan(
                {"id": "x", "title": "t", "agent_id": a}, {"id": "x", "title": "u", "agent_id": a}
            ),
            {a},
            5,
        )
        == "duplicate_subtask"
    )
    assert (
        check_plan(
            plan(
                {"id": "x", "title": "t", "agent_id": a}, {"id": "y", "title": "u", "agent_id": a}
            ),
            {a},
            1,
        )
        == "too_many_subtasks"
    )
    assert (
        check_plan(plan({"id": "x", "title": "t", "agent_id": a, "depends_on": ["nope"]}), {a}, 5)
        == "unknown_dependency"
    )
    assert (
        check_plan(plan({"id": "x", "title": "t", "agent_id": a, "depends_on": ["x"]}), {a}, 5)
        == "unknown_dependency"
    )
    cycle = plan(
        {"id": "x", "title": "t", "agent_id": a, "depends_on": ["y"]},
        {"id": "y", "title": "u", "agent_id": a, "depends_on": ["x"]},
    )
    assert check_plan(cycle, {a}, 5) == "dependency_cycle"


def test_completeness_is_computed_from_the_real_results_and_failures_stay_open_until_redone() -> (
    None
):
    done = ChildResult("A", "Draft", TaskStatus.COMPLETED, "text", None, "c1")
    failed = ChildResult("B", "Check", TaskStatus.FAILED, None, "boom", "c2")
    state, refs = completeness([done, failed])
    assert (
        state["complete"] is False
        and [u["why"] for u in state["unresolved"]] == ["failed"]
        and len(refs) == 2
    )
    assert "failed: Check" in completion_note(state) and "1 of 2" in completion_note(state)
    same_title = ChildResult(
        "C", "Check", TaskStatus.COMPLETED, "fixed", None, "c3"
    )  # no structured link
    still, _ = completeness(
        [same_title], prior_refs=refs, prior_unresolved=state["unresolved"], plan_verified=True
    )
    assert still["complete"] is False and [u["child_id"] for u in still["unresolved"]] == [
        "c2"
    ]  # a title proves nothing
    wrong = ChildResult(
        "C", "Other", TaskStatus.COMPLETED, "fixed", None, "c3", retry_of="c1"
    )  # c1 never failed
    unrelated, _ = completeness(
        [wrong], prior_refs=refs, prior_unresolved=state["unresolved"], plan_verified=True
    )
    assert unrelated["complete"] is False
    redo = ChildResult("C", "A new title", TaskStatus.COMPLETED, "fixed", None, "c3", retry_of="c2")
    after, refs2 = completeness(
        [redo], prior_refs=refs, prior_unresolved=state["unresolved"], plan_verified=True
    )
    assert (
        after["complete"] is True and len(refs2) == 3
    )  # the explicit retry resolves it, whatever it is called; every piece of work stays referenced
    failed_retry = ChildResult("D", "Again", TaskStatus.FAILED, None, "boom", "c4", retry_of="c2")
    open_still, _ = completeness(
        [failed_retry], prior_refs=refs, prior_unresolved=state["unresolved"], plan_verified=True
    )
    assert [u["child_id"] for u in open_still["unresolved"]] == [
        "c2",
        "c4",
    ]  # a failed retry resolves nothing
    empty = ChildResult("A", "Draft", TaskStatus.COMPLETED, "", None, "c4")
    assert completeness([empty])[0]["complete"] is False  # finished with nothing is not complete
    timed = ChildResult("A", "Slow", TaskStatus.CANCELLED, None, None, "c5", timed_out=True)
    assert "timed out: Slow" in completion_note(completeness([timed])[0])
    assert (
        completeness([done], not_started=1, plan_verified=True)[0]["complete"] is False
    )  # planned work is still waiting
    verified, _ = completeness([done], plan_verified=True)
    assert (
        verified["complete"] is True
        and verified["coverage"] == "verified"
        and verified["reasons"] == []
    )
    unplanned, _ = completeness(
        [done]
    )  # the same finished work, but nothing says it is the whole request
    assert unplanned["complete"] is False and unplanned["coverage"] == "unverified"
    assert "no plan recorded" in unplanned["reasons"][
        0
    ] and "Coverage not verified" in completion_note(unplanned)
    stopped, _ = completeness([done], plan_verified=True, stopped="turn_limit")
    assert (
        stopped["complete"] is False
        and "turn limit" in stopped["reasons"][0]
        and "stopped early" in completion_note(stopped)
    )


def test_the_roster_shows_skills_and_the_coordination_protocol() -> None:
    text = roster_text(
        [
            {
                "id": "i",
                "name": "Ana",
                "tier": "nano",
                "description": "d",
                "skills": ["Copywriting"],
                "tools": [],
            }
        ]
    )
    assert (
        "Skills: Copywriting" in text
        and "plan_work" in text
        and "Never delegate the same work twice" in text
    )


# ------------------------------------------------------------------ planning and dependency waves


def test_independent_subtasks_start_now_and_a_dependent_one_waits_for_the_next_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()

    def lead(o: Ops, r: ModelRequest) -> ModelResponse:
        ids = o.roster(r)
        a, b = ids["Social Media Agent"], ids["Research Agent"]
        return reply(
            "Planning",
            (
                plan_of(a, b),
                use(
                    "delegate_task",
                    agent_id=a,
                    title="Draft posts",
                    instructions="Draft three posts",
                    subtask_id="s1",
                    expected_output="three posts",
                ),
                use(
                    "delegate_task",
                    agent_id=b,
                    title="Check the market",
                    instructions="Check the market",
                    subtask_id="s2",
                ),  # needs s1's result
            ),
        )

    def reassess(o: Ops, r: ModelRequest, prompt: str) -> ModelResponse | None:
        if "Planned, NOT started yet" not in prompt:
            return None
        b = o.roster(r)["Research Agent"]
        return reply(
            "Continuing",
            (
                use(
                    "delegate_task",
                    agent_id=b,
                    title="Check the market",
                    instructions="Check the market using the posts",
                    subtask_id="s2",
                ),
            ),
        )

    brain.lead, brain.reassess = lead, reassess
    world, principal, cid = setup(monkeypatch, brain)
    run(world, principal)
    parent, kids = children_of(world, principal)
    assert [k.title for k in kids] == ["Draft posts"]  # s2 was held back: it needs s1's result
    out = step_output(world, principal, parent)
    assert out["escalation_denied"] == ["dependency_pending"] and [
        s["id"] for s in out["plan"]["subtasks"]
    ] == ["s1", "s2"]
    assert out["plan"]["constraints"] == ["budget under 500", "no weekend posts"]
    reassessment = synth_of(world, principal, parent.id)
    assert (
        reassessment.input["reassess"] is True
        and reassessment.input["completeness"]["not_started"] == 1
    )
    final = synth_of(world, principal, reassessment.id)
    state = final.input["completeness"]
    assert (
        state["complete"] is True
        and state["unresolved"] == []
        and len(final.input["references"]) == 2
    )
    result = step_output(world, principal, final)
    assert (
        result["complete"] is True
        and len(result["references"]) == 2
        and "[Not complete" not in result["text"]
    )
    message = agent_messages(world, principal, cid)[-1]
    assert (
        message.startswith("FINAL")
        and message.count("RESULT[") == 2
        and "no weekend posts" in message
    )
    assert (
        sum(r.turns[0].text.startswith("Draft three posts") for r in brain.requests) == 1
    )  # never delegated twice


def test_only_planned_authorized_specialists_get_work(monkeypatch: pytest.MonkeyPatch) -> None:
    brain = Ops()

    def lead(o: Ops, r: ModelRequest) -> ModelResponse:
        ids = o.roster(r)
        a, b = ids["Social Media Agent"], ids["Research Agent"]

        def sub(agent: str) -> dict[str, Any]:
            return {"subtasks": [{"id": "s1", "title": "t", "agent_id": agent}]}

        return reply(
            "x",
            (
                use(
                    "plan_work", objective="o", **sub(OTHER)
                ),  # another tenant's (or unknown) agent
                use("plan_work", objective="o", **sub(str(UUID(int=0)))),
                use("plan_work", objective="o", **sub(a)),  # valid: recorded
                use(
                    "delegate_task", agent_id=b, title="t", instructions="job", subtask_id="s1"
                ),  # plan says s1 is for a
                use(
                    "delegate_task", agent_id=a, title="t", instructions="job"
                ),  # no subtask id although a plan exists
                use(
                    "delegate_task", agent_id=a, title="t", instructions="job one", subtask_id="s1"
                ),  # fine
                use(
                    "delegate_task", agent_id=a, title="t", instructions="job two", subtask_id="s1"
                ),  # one subtask, one worker
            ),
        )

    brain.lead = lead
    world, principal, _ = setup(monkeypatch, brain)
    other = world.owner(world.orgs[1].tenant_id)
    run(world, principal)
    parent, kids = children_of(world, principal)
    assert len(kids) == 1 and kids[0].input["delegation"]["subtask_id"] == "s1"
    assert step_output(world, principal, parent)["escalation_denied"] == [
        "unknown_agent", "unknown_agent", "plan_agent_mismatch", "unplanned_delegation", "already_delegated",
    ]  # fmt: skip
    assert world.tasks.list_tasks(other, limit=50) == []  # nothing crossed into the other tenant


def test_a_disabled_specialist_or_a_coordinator_cannot_be_planned_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    seen: dict[str, str] = {}

    def lead(o: Ops, r: ModelRequest) -> ModelResponse:
        seen.update(o.roster(r))
        return reply("x", ())

    brain.lead = lead
    world, principal, _ = setup(monkeypatch, brain)
    off = next(a for a in world.agents.list(principal) if a.name == "Research Agent")
    lead_agent = next(a for a in world.agents.list(principal) if a.name == "Lead Agent")
    world.agents.update(principal, off.id, AgentUpdate(enabled=False))
    brain.lead = lambda o, r: reply(
        "x",
        (
            use(
                "plan_work",
                objective="o",
                subtasks=[{"id": "s1", "title": "t", "agent_id": str(off.id)}],
            ),
            use(
                "plan_work",
                objective="o",
                subtasks=[{"id": "s1", "title": "t", "agent_id": str(lead_agent.id)}],
            ),
        ),
    )
    run(world, principal)
    parent = next(t for t in world.tasks.list_tasks(principal, limit=50) if t.conversation_id)
    assert "plan" not in step_output(world, principal, parent)
    assert children_of(world, principal)[1] == []


# ------------------------------------------------------------------ failures, reassessment, deadlines


def lead_one(
    title: str = "Job 0", instructions: str = "Do job 0"
) -> Callable[[Ops, ModelRequest], ModelResponse]:
    def lead(o: Ops, r: ModelRequest) -> ModelResponse:
        agent = o.roster(r)["Social Media Agent"]
        return reply(
            "Asking",
            (use("delegate_task", agent_id=agent, title=title, instructions=instructions),),
        )

    return lead


def test_a_failed_worker_is_reassessed_and_a_retry_with_another_specialist_completes_the_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.fail_on = {"Do job 0"}
    brain.lead = lead_one()

    def reassess(o: Ops, r: ModelRequest, prompt: str) -> ModelResponse | None:
        assert (
            "FAILED" in prompt and "there is no result" in prompt
        )  # it sees the truth, not a guess
        other = o.roster(r)["Research Agent"]
        ref = re.search(r"\(ref ([0-9a-f-]{36})\)", prompt)
        assert ref is not None  # the Lead is given the failed worker's ref
        return reply(
            "Retrying elsewhere",
            (
                use(
                    "delegate_task",
                    agent_id=other,
                    title="A completely different title",
                    instructions="Handle that another way",
                    retry_of=ref.group(1),
                ),
            ),
        )

    brain.reassess = reassess
    world, principal, cid = setup(monkeypatch, brain)
    run(world, principal)
    parent, kids = children_of(world, principal)
    assert [k.status for k in kids] == [TaskStatus.FAILED]
    first = synth_of(world, principal, parent.id)
    assert first.input["reassess"] is True and first.input["completeness"]["complete"] is False
    final = synth_of(world, principal, first.id)
    state = final.input["completeness"]
    assert state["unresolved"] == []  # the same work, done by someone else: the failure is resolved
    assert (
        state["coverage"] == "unverified" and state["complete"] is False
    )  # but no plan vouches for coverage
    statuses = [r["status"] for r in final.input["references"]]
    assert statuses == ["failed", "completed"]  # the failed attempt stays on record
    last = agent_messages(world, principal, cid)[-1]
    assert "[Coverage not verified" in last and "[Not complete" not in last


def test_work_that_still_fails_is_never_reported_as_complete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.fail_on = {"Do job 0"}
    brain.lead = lead_one()
    brain.reassess = lambda o, r, p: reply(
        "Trying again",
        (
            use(
                "delegate_task",
                agent_id=o.roster(r)["Social Media Agent"],
                title="Job 0",
                instructions="Do job 0 again",
            ),
        ),
    )
    world, principal, cid = setup(monkeypatch, brain)
    run(world, principal)
    parent, _ = children_of(world, principal)
    first = synth_of(world, principal, parent.id)
    final = synth_of(world, principal, first.id)
    assert final.input["reassess"] is False  # the round limit: no endless retries
    assert [
        t
        for t in world.tasks.list_tasks(principal, limit=200)
        if t.input.get("synthesis_of") == str(final.id)
    ] == []
    out = step_output(world, principal, final)
    assert (
        out["complete"] is False
        and "[Not complete: 0 of 2 delegated subtasks finished (failed: Job 0, Job 0)"
        in out["text"]
    )
    assert "[Not complete" in agent_messages(world, principal, cid)[-1]


def test_a_reassessment_that_answers_directly_keeps_the_failure_visible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.fail_on = {"Do job 0"}
    brain.lead = lead_one()
    world, principal, cid = setup(monkeypatch, brain)  # the default reassess answers itself
    run(world, principal)
    parent, _ = children_of(world, principal)
    out = step_output(world, principal, synth_of(world, principal, parent.id))
    assert out["complete"] is False and out["references"][0]["status"] == "failed"
    assert out["text"].endswith("(failed: Job 0).]")


def test_a_worker_that_never_finishes_is_cancelled_as_timed_out_and_never_blocks_the_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.lead = lead_one()
    world, principal, cid = setup(monkeypatch, brain)
    policy = world.runner._delegation
    assert policy is not None
    world.runner._delegation = dataclasses.replace(policy, child_deadline_seconds=60)
    world.runner.run_once(
        principal, "test"
    )  # the Lead's turn only: the child is queued and then ignored
    later = datetime.now(UTC) + timedelta(hours=2)
    world.task_repo._clock = lambda: later  # the store's clock moves on
    run(world, principal)
    parent, kids = children_of(world, principal)
    assert kids[0].status is TaskStatus.CANCELLED
    assert not any("Do job 0" in r.turns[0].text for r in brain.requests)  # it never ran
    out = step_output(world, principal, synth_of(world, principal, parent.id))
    assert "TIMED OUT" in brain.requests[-1].turns[0].text or "timed out" in out["text"]
    assert out["complete"] is False and "timed out: Job 0" in out["text"]


# ------------------------------------------------------------------ context, cost


def test_a_worker_gets_only_its_instructions_and_the_expected_output_not_the_whole_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.lead = lambda o, r: reply(
        "x",
        (
            use(
                "delegate_task",
                agent_id=o.roster(r)["Social Media Agent"],
                title="Posts",
                instructions="Write three posts",
                expected_output="three short posts",
            ),
        ),
    )
    world, principal, _ = setup(monkeypatch, brain)
    run(world, principal)
    _, kids = children_of(world, principal)
    prompt = world.tasks.steps(principal, kids[0].id)[0].input["model"]["prompt"]
    assert prompt == "Write three posts\n\nExpected output: three short posts"
    assert "Plan a launch carousel" not in prompt  # the user's own words stay with the Lead


def test_a_simple_job_uses_the_cheapest_configured_tier_and_never_a_stronger_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    world, principal, _ = setup(monkeypatch, brain)
    research = next(a for a in world.agents.list(principal) if a.name == "Research Agent")
    world.agents.create_version(
        principal, research.id, AgentVersionCreate(tier="worker", publish=True)
    )
    brain.lead = lambda o, r: reply(
        "x",
        (
            use(
                "delegate_task",
                agent_id=str(research.id),
                title="Quick",
                instructions="Quick lookup",
                effort="simple",
            ),
            use("delegate_task", agent_id=str(research.id), title="Deep", instructions="Deep dive"),
        ),
    )
    run(world, principal)
    _, kids = children_of(world, principal)
    alias = {k.title: world.tasks.steps(principal, k.id)[0].input["model"]["model"] for k in kids}
    assert alias == {
        "Quick": "nano",
        "Deep": "worker",
    }  # simple work on the cheaper model, the rest on the agent's own


def test_a_tenants_workforce_never_includes_another_tenants_agents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.lead = lambda o, r: reply(
        "x", (use("delegate_task", agent_id=OTHER, title="t", instructions="i"),)
    )
    world, principal, _ = setup(monkeypatch, brain)
    other = world.owner(world.orgs[1].tenant_id)
    foreign = str(world.agents.list(other)[0].id)
    brain.lead = lambda o, r: reply(
        "x", (use("delegate_task", agent_id=foreign, title="t", instructions="i"),)
    )
    run(world, principal)
    assert children_of(world, principal)[1] == [] and foreign not in brain.requests[0].system
    assert world.tasks.list_tasks(other, limit=50) == []


# ------------------------------------------------------------------ what real models do, and what they must not see


def walk(schema: Any, path: str = "") -> list[tuple[str, dict[str, Any]]]:
    out: list[tuple[str, dict[str, Any]]] = []
    if isinstance(schema, dict):
        out.append((path, schema))
        for key, value in schema.items():
            out += walk(value, f"{path}/{key}")
    elif isinstance(schema, list):
        for i, value in enumerate(schema):
            out += walk(value, f"{path}[{i}]")
    return out


def test_the_orchestration_tool_schemas_suit_strict_function_calling_providers() -> None:
    from app.execution.delegation import DELEGATE_SPEC, PLAN_SPEC, WORKFORCE_SPEC

    for spec in (PLAN_SPEC, DELEGATE_SPEC, WORKFORCE_SPEC):
        assert (
            re.fullmatch(r"[A-Za-z0-9_-]{1,64}", spec.name)
            and spec.input_schema["type"] == "object"
        )
        for where, node in walk(spec.input_schema):
            if "enum" in node:
                assert "type" in node, (
                    f"{spec.name}{where}: an enum needs a type for strict providers"
                )
            assert (
                "$ref" not in node and "anyOf" not in node and "oneOf" not in node
            )  # the common subset


def test_sloppy_but_harmless_model_arguments_are_accepted_and_still_authorized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()

    def lead(o: Ops, r: ModelRequest) -> ModelResponse:
        # an agent NAME instead of an id, nulls for optional fields, invented extra keys
        return reply(
            "x",
            (
                use(
                    "plan_work",
                    objective="o",
                    constraints=None,
                    notes="extra",
                    subtasks=[
                        {
                            "id": "s1",
                            "title": "t",
                            "agent_id": "social media agent",
                            "depends_on": None,
                            "priority": 1,
                        }
                    ],
                ),
                use(
                    "delegate_task",
                    agent_id="Social Media Agent",
                    title="Posts",
                    instructions="Write posts",
                    subtask_id="s1",
                    tools=None,
                    expected_output=None,
                    effort=None,
                    confidence="high",
                ),
                use(
                    "delegate_task", agent_id="Finance Director", title="x", instructions="y"
                ),  # no such agent
            ),
        )

    brain.lead = lead
    world, principal, _ = setup(monkeypatch, brain)
    run(world, principal)
    parent, kids = children_of(world, principal)
    assert [k.title for k in kids] == ["Posts"]  # the name resolved to the roster id
    assert step_output(world, principal, parent)["escalation_denied"] == [
        "invalid_request"
    ]  # an unknown name stays refused


def test_a_refusal_tells_the_model_what_to_do_next() -> None:
    from app.execution.delegation import refusal_text

    assert "do NOT delegate it now" in refusal_text("delegation", "dependency_pending")
    assert "list_workforce" in refusal_text("plan", "unknown_agent")
    assert refusal_text("plan", "weird").endswith("choose differently.")


def test_the_whole_flow_keeps_every_model_call_inside_its_tier_limits_and_keys_out_of_view(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.llm.config import SUPPORTED_PROVIDERS
    from app.llm.contracts import TIER_RANK
    from app.memory.models import ConversationCreate, TurnCreate

    secret = "nvapi-TOPSECRET-0123456789abcdef"
    brain = Ops()
    brain.fail_on = {"Do job 0"}

    def lead(o: Ops, r: ModelRequest) -> ModelResponse:
        ids = o.roster(r)
        return reply(
            "x",
            (
                use(
                    "delegate_task",
                    agent_id=ids["Social Media Agent"],
                    title="Job 0",
                    instructions="Do job 0",
                    effort="simple",
                ),
                use(
                    "delegate_task",
                    agent_id=ids["Research Agent"],
                    title="Job 1",
                    instructions="Do job 1",
                ),
            ),
        )

    brain.lead = lead
    brain.reassess = lambda o, r, p: reply(
        "Retry",
        (
            use(
                "delegate_task",
                agent_id=o.roster(r)["Research Agent"],
                title="Job 0",
                instructions="Handle it",
            ),
        ),
    )
    monkeypatch.setitem(SUPPORTED_PROVIDERS, "nvidia", lambda key: brain)
    world = OrchestrationWorld({"NVIDIA_API_KEY": secret, "NEXORO_LIVE_MODEL": "m"})
    principal = world.owner(world.orgs[0].tenant_id)
    lead_agent = next(a for a in world.agents.list(principal) if a.name == "Lead Agent")
    cid = world.memory.create_conversation(
        principal, ConversationCreate(agent_id=lead_agent.id, title="t")
    ).id
    world.turns.send_turn(principal, cid, TurnCreate(content="Do both jobs"), world.tier_aliases)
    run(world, principal)
    assert len(brain.requests) >= 5 and any(r.max_tier == "worker" for r in brain.requests)
    for request in brain.requests:
        assert (
            secret not in request.model_dump_json()
            and "NVIDIA_API_KEY" not in request.model_dump_json()
        )
        assert request.tenant_id == principal.tenant.tenant_id
    for task in world.tasks.list_tasks(
        principal, limit=200
    ):  # every model step asks for a tier its agent may use
        assert task.agent_id is not None
        ceiling = world.tasks.agent_tier(principal, task.agent_id)
        for step in world.tasks.steps(principal, task.id):
            if "model" in step.input:
                assert TIER_RANK[step.input["model"]["model"]] <= TIER_RANK[ceiling], task.title
    assert all(
        m.content and secret not in m.content
        for m in world.memory.messages(principal, cid, 100, None)
    )
    specialists = [r for r in brain.requests if r.turns[0].text.startswith(("Do job", "Handle"))]
    assert {r.max_tokens for r in specialists} == {1024} and all(
        r.max_tier == "nano" for r in specialists
    )


def test_a_coordinator_gets_room_for_tool_calls_and_a_consolidation_room_for_several_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.lead = lead_one()
    world, principal, _ = setup(monkeypatch, brain)
    run(world, principal)
    lead_calls = [
        r
        for r in brain.requests
        if any(t.name == "delegate_task" for t in r.tools)
        and not r.turns[0].text.startswith("Work you")
    ]
    assert lead_calls and all(
        r.max_tokens >= 2048 for r in lead_calls
    )  # 1024 truncates a plan with delegations
    consolidations = [r for r in brain.requests if r.turns[0].text.startswith("Work you delegated")]
    assert consolidations and all(r.max_tokens == 2048 for r in consolidations)
    workers = [r for r in brain.requests if r.turns[0].text.startswith("Do job")]
    assert workers and all(r.max_tokens == 1024 for r in workers)  # cheap work stays cheap


def test_independent_subtasks_are_eligible_to_run_at_the_same_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.lead = lambda o, r: reply(
        "x",
        (
            use(
                "delegate_task",
                agent_id=o.roster(r)["Social Media Agent"],
                title="A",
                instructions="Do A",
            ),
            use(
                "delegate_task",
                agent_id=o.roster(r)["Research Agent"],
                title="B",
                instructions="Do B",
            ),
        ),
    )
    world, principal, _ = setup(monkeypatch, brain)
    world.runner.run_once(principal, "lead")  # only the Lead's turn
    _, kids = children_of(world, principal)
    assert {k.status for k in kids} == {TaskStatus.QUEUED} and len(kids) == 2  # both wait together
    first, second = world.tasks.claim(principal, "w1"), world.tasks.claim(principal, "w2")
    assert (
        first is not None and second is not None and first.id != second.id
    )  # two workers take one each


def test_a_simple_request_is_answered_without_any_delegation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.lead = lambda o, r: reply("Four.")
    world, principal, cid = setup(monkeypatch, brain)
    run(world, principal)
    assert children_of(world, principal)[1] == [] and agent_messages(world, principal, cid) == [
        "Four."
    ]
    assert not [t for t in world.tasks.list_tasks(principal, limit=50) if "synthesis_of" in t.input]


def test_a_delegation_stops_when_the_tenant_budget_is_exhausted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.execution import runner as runner_module

    brain = Ops()
    brain.lead = lead_one()
    world, principal, _ = setup(monkeypatch, brain)

    def exhausted(*_: Any) -> int:
        raise runner_module._StopError("token_budget_exhausted")

    # the delegation path must consult the same budget gate as every model call
    monkeypatch.setattr(world.runner, "_check_budget", exhausted)
    task = next(t for t in world.tasks.list_tasks(principal, limit=50) if t.conversation_id)
    step = world.tasks.steps(principal, task.id)[0]
    agent = next(a for a in world.agents.list(principal) if a.name == "Social Media Agent")
    refused = world.runner._delegate(
        principal,
        task,
        step,
        "worker",
        {"agent_id": str(agent.id), "title": "t", "instructions": "i"},
    )
    assert refused == "token_budget_exhausted" and children_of_safe(world, principal) == []


def children_of_safe(world: OrchestrationWorld, principal: Any) -> list[Task]:
    return [t for t in world.tasks.list_tasks(principal, limit=100) if t.parent_task_id is not None]


# ------------------------------------------------------------------ unstarted planned work and refusal feedback


def two_independent(o: Ops, r: ModelRequest) -> tuple[str, str, ToolUse]:
    ids = o.roster(r)
    a, b = ids["Social Media Agent"], ids["Research Agent"]
    plan = use(
        "plan_work",
        objective="o",
        subtasks=[
            {"id": "s1", "title": "Posts", "agent_id": a},
            {"id": "s2", "title": "Market", "agent_id": b},
        ],
    )
    return a, b, plan


def delegate(agent: str, sid: str, text: str, **extra: Any) -> ToolUse:
    return use(
        "delegate_task",
        agent_id=agent,
        title=text,
        instructions=f"Do {text}",
        subtask_id=sid,
        **extra,
    )


def all_children(world: OrchestrationWorld, principal: Any) -> list[Task]:
    return [
        t
        for t in world.tasks.list_tasks(principal, limit=200)
        if t.parent_task_id is not None and "delegation" in t.input
    ]


def test_an_independent_planned_subtask_that_is_never_delegated_is_unstarted_and_reassessed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()

    def lead(o: Ops, r: ModelRequest) -> ModelResponse:
        a, _, plan = two_independent(o, r)
        return reply(
            "Starting", (plan, delegate(a, "s1", "Posts"))
        )  # s2 is independent but never delegated

    def reassess(o: Ops, r: ModelRequest, prompt: str) -> ModelResponse | None:
        assert (
            "s2: Market (its delegation was refused or never made)" in prompt
        )  # told exactly what is missing
        return reply("Now the rest", (delegate(o.roster(r)["Research Agent"], "s2", "Market"),))

    brain.lead, brain.reassess = lead, reassess
    world, principal, cid = setup(monkeypatch, brain)
    run(world, principal)
    parent, _ = children_of(world, principal)
    first = synth_of(world, principal, parent.id)
    assert first.input["reassess"] is True and first.input["completeness"]["not_started"] == 1
    assert (
        first.input["completeness"]["complete"] is False
    )  # one child finished, yet the work is not complete
    final = synth_of(world, principal, first.id)
    assert final.input["completeness"]["complete"] is True and sorted(
        final.input["delegated_subtasks"]
    ) == ["s1", "s2"]
    assert (
        len(all_children(world, principal)) == 2
        and "[Not complete" not in agent_messages(world, principal, cid)[-1]
    )


def test_a_refusal_next_to_a_success_is_shown_to_the_lead_which_corrects_it_without_duplicating_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()

    def lead(o: Ops, r: ModelRequest) -> ModelResponse:
        a, b, plan = two_independent(o, r)
        return reply(
            "Go", (plan, delegate(a, "s1", "Posts"), delegate(b, "s2", "Market", effort="enormous"))
        )  # s2 is refused

    def follow_up(o: Ops, r: ModelRequest) -> ModelResponse:
        tool_results = [t for t in r.turns if t.role == "tool"]
        assert any(
            t.is_error and "delegation refused: invalid_request" in t.text for t in tool_results
        )  # the refusal arrived
        assert any(
            '"status": "queued"' in t.text for t in tool_results
        )  # next to the success it must not undo
        a, b, _ = two_independent(o, r)
        if sum('"status": "queued"' in t.text for t in tool_results) >= 3:  # both delegated: finish
            return reply("Both are delegated.")
        return reply(
            "Fixed", (delegate(a, "s1", "Posts"), delegate(b, "s2", "Market"))
        )  # s1 is repeated, s2 corrected

    brain.lead, brain.follow_up = lead, follow_up
    world, principal, cid = setup(monkeypatch, brain)
    run(world, principal)
    kids = all_children(world, principal)
    assert (
        sorted(k.input["delegation"]["subtask_id"] for k in kids) == ["s1", "s2"]
        and len({k.id for k in kids}) == 2
    )  # no twin of s1
    assert (
        sum(r.turns[0].text.startswith("Do Posts") for r in brain.requests) == 1
    )  # the worker ran once
    parent, _ = children_of(world, principal)
    out = step_output(world, principal, parent)
    assert (
        out["escalation_denied"] == ["invalid_request"] and out["turns"] == 3
    )  # recorded, and a second turn was used
    assert [c["subtask_id"] for c in out["delegation"]["children"]] == ["s1", "s2"]
    assert (
        synth_of(world, principal, parent.id).input["completeness"]["complete"] is True
    )  # both delegated, both done
    assert agent_messages(world, principal, cid)[-1].startswith("FINAL")


def test_a_lead_that_ignores_the_refusal_cannot_make_the_answer_look_complete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()

    def lead(o: Ops, r: ModelRequest) -> ModelResponse:
        a, b, plan = two_independent(o, r)
        return reply(
            "Go", (plan, delegate(a, "s1", "Posts"), delegate(b, "s2", "Market", effort="enormous"))
        )

    brain.lead = lead
    brain.follow_up = lambda o, r: reply(
        "All done, nothing else is needed."
    )  # it sees the refusal and carries on regardless
    world, principal, cid = setup(monkeypatch, brain)
    run(world, principal)  # the default reassessment answers directly too
    parent, _ = children_of(world, principal)
    first = synth_of(world, principal, parent.id)
    assert first.input["completeness"]["not_started"] == 1 and first.input["reassess"] is True
    out = step_output(world, principal, synth_of(world, principal, parent.id))
    assert out["complete"] is False and "1 planned step(s) never started" in out["text"]
    assert "[Not complete" in agent_messages(world, principal, cid)[-1]
    assert len(all_children(world, principal)) == 1  # nothing was invented to fill the gap


def test_refusal_corrections_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    brain = Ops()
    turns = {"n": 0}

    def lead(o: Ops, r: ModelRequest) -> ModelResponse:
        turns["n"] += 1
        a, b, _ = two_independent(o, r)
        return reply(
            "Go", (delegate(a, "s1", "Posts"), delegate(b, "s2", "Market", effort="enormous"))
        )

    def follow_up(o: Ops, r: ModelRequest) -> ModelResponse:
        turns["n"] += 1
        a, b, _ = two_independent(o, r)
        return reply(
            "Again", (delegate(a, "s1", "Posts"), delegate(b, "s2", "Market", effort="enormous"))
        )  # refused every time

    brain.lead, brain.follow_up = lead, follow_up
    world, principal, _ = setup(monkeypatch, brain)
    run(world, principal)
    assert turns["n"] == 3  # the first turn plus max_corrections (2): then it stops asking
    parent, _ = children_of(world, principal)
    out = step_output(world, principal, parent)
    assert (
        out["escalation_denied"] == ["invalid_request"] * 3
        and len(all_children(world, principal)) == 1
    )


def test_a_failure_in_a_correction_turn_keeps_the_work_already_handed_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()

    def lead(o: Ops, r: ModelRequest) -> ModelResponse:
        a, b, _ = two_independent(o, r)
        return reply(
            "Go", (delegate(a, "s1", "Posts"), delegate(b, "s2", "Market", effort="enormous"))
        )

    def follow_up(o: Ops, r: ModelRequest) -> ModelResponse:
        raise ModelError("provider_rejected")  # the model fails while the Lead is correcting

    brain.lead, brain.follow_up = lead, follow_up
    world, principal, _ = setup(monkeypatch, brain)
    run(world, principal)
    parent, kids = children_of(world, principal)
    assert (
        parent.status is TaskStatus.COMPLETED and len(kids) == 1
    )  # not retried: a retry could delegate twice
    assert [
        c["subtask_id"] for c in step_output(world, principal, parent)["delegation"]["children"]
    ] == ["s1"]


# ------------------------------------------------------------------ the Lead keeps going after a delegation; coverage is guarded in code


def lead_sequence(
    *steps: Callable[[Ops, ModelRequest], ModelResponse],
) -> Callable[[Ops, ModelRequest], ModelResponse]:
    """A model that makes one tool call per reply (many do): the n-th Lead reply is steps[n]; after
    the last step it answers with text only."""
    count = {"n": 0}

    def respond(o: Ops, r: ModelRequest) -> ModelResponse:
        n = count["n"]
        count["n"] += 1
        return steps[n](o, r) if n < len(steps) else reply("Everything is delegated.")

    return respond


def one_call(
    agent_name: str, sid: str | None, title: str, **extra: Any
) -> Callable[[Ops, ModelRequest], ModelResponse]:
    def step(o: Ops, r: ModelRequest) -> ModelResponse:
        args = {
            "agent_id": o.roster(r)[agent_name],
            "title": title,
            "instructions": f"Do {title}",
            **extra,
        }
        if sid:
            args["subtask_id"] = sid
        return reply(f"Delegating {title}", (use("delegate_task", **args),))

    return step


def plan_step(o: Ops, r: ModelRequest) -> ModelResponse:
    a, b, plan = two_independent(o, r)
    return reply("Planning", (plan,))


def test_two_independent_delegations_across_separate_lead_turns_complete_a_planned_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.follow_up = lead_sequence(
        one_call("Social Media Agent", "s1", "Posts"), one_call("Research Agent", "s2", "Market")
    )
    brain.lead = plan_step  # reply 1: the plan; follow_up replies 2..: one delegation per reply, then a final text
    world, principal, cid = setup(monkeypatch, brain)
    run(world, principal)
    kids = all_children(world, principal)
    assert sorted(k.input["delegation"]["subtask_id"] for k in kids) == ["s1", "s2"]
    assert (
        {k.agent_id for k in kids}
        and len({k.agent_id for k in kids}) == 2
        and len({k.id for k in kids}) == 2
    )
    assert all(k.status is TaskStatus.COMPLETED for k in kids)
    assert (
        sum(r.turns[0].text.startswith("Do Posts") for r in brain.requests) == 1
    )  # each worker ran once
    assert sum(r.turns[0].text.startswith("Do Market") for r in brain.requests) == 1
    parent, _ = children_of(world, principal)
    out = step_output(world, principal, parent)
    assert (
        out["turns"] == 4
        and "stopped" not in out
        and [c["subtask_id"] for c in out["delegation"]["children"]] == ["s1", "s2"]
    )
    final = synth_of(world, principal, parent.id)
    state = final.input["completeness"]
    assert (
        state["complete"] is True and state["coverage"] == "verified" and state["reasons"] == []
    )  # fully addressed
    result = step_output(world, principal, final)
    assert (
        result["complete"] is True
        and result["text"].startswith("FINAL")
        and result["text"].count("RESULT[") == 2
    )
    assert "[Not complete" not in agent_messages(world, principal, cid)[-1]


def test_every_tool_call_of_a_response_gets_its_result_in_order_and_the_lead_resumes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    seen: dict[str, Any] = {}

    def lead(o: Ops, r: ModelRequest) -> ModelResponse:
        a, b, plan = two_independent(o, r)
        calls = (
            use("list_workforce"),
            plan,
            delegate(a, "s1", "Posts"),
            delegate(b, "s2", "Market"),
            use("no_such_tool", x=1),
        )
        seen["ids"] = [c.id for c in calls]
        return reply("All at once", calls)

    def follow_up(o: Ops, r: ModelRequest) -> ModelResponse:
        seen["results"] = [(t.tool_use_id, t.is_error, t.text) for t in r.turns if t.role == "tool"]
        return reply("Done.")

    brain.lead, brain.follow_up = lead, follow_up
    world, principal, _ = setup(monkeypatch, brain)
    run(world, principal)
    assert [rid for rid, _, _ in seen["results"]] == seen[
        "ids"
    ]  # one result per call, in the same order
    by_id = {rid: (err, text) for rid, err, text in seen["results"]}
    assert by_id[seen["ids"][4]] == (True, "unknown tool")
    assert (
        '"status": "queued"' in by_id[seen["ids"][2]][1]
        and '"status": "queued"' in by_id[seen["ids"][3]][1]
    )
    assert len(all_children(world, principal)) == 2


def test_the_lead_is_resumed_with_the_real_results_when_the_workers_finish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.lead = plan_step
    brain.follow_up = lead_sequence(
        one_call("Social Media Agent", "s1", "Posts"), one_call("Research Agent", "s2", "Market")
    )
    world, principal, cid = setup(monkeypatch, brain)
    run(world, principal)
    consolidation = next(
        r for r in brain.requests if r.turns[0].text.startswith("Work you delegated")
    )
    prompt = consolidation.turns[0].text
    assert (
        "RESULT[Do Posts]" in prompt and "RESULT[Do Market]" in prompt
    )  # the workers' actual text, not a guess
    assert (
        agent_messages(world, principal, cid)[0] == "Everything is delegated."
    )  # the Lead's own closing reply


def test_a_repeated_delegation_is_one_task_and_one_worker_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    same = one_call("Social Media Agent", None, "Posts")
    brain.lead = same
    brain.follow_up = same  # the Lead repeats the identical call
    world, principal, _ = setup(monkeypatch, brain)
    run(world, principal)
    parent, kids = children_of(world, principal)
    out = step_output(world, principal, parent)
    assert (
        len(all_children(world, principal)) == 1
        and sum(r.turns[0].text.startswith("Do Posts") for r in brain.requests) == 1
    )
    assert (
        out["turns"] == 2 and "stopped" not in out
    )  # a pure repeat ends the step: no loop, no twin


def test_the_scenario_one_failure_replayed_one_delegation_never_makes_the_request_complete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.lead = one_call(
        "Social Media Agent", None, "Posts"
    )  # announces two parts, delegates one, no plan
    brain.follow_up = lambda o, r: reply("I have delegated the social media part.")

    def reassess(o: Ops, r: ModelRequest, prompt: str) -> ModelResponse | None:
        assert (
            "cannot verify that the results above cover the WHOLE request" in prompt
        )  # the Lead is told so
        return None  # it answers without delegating the competitor research

    brain.reassess = reassess
    world, principal, cid = setup(monkeypatch, brain)
    run(world, principal)
    parent, _ = children_of(world, principal)
    first = synth_of(world, principal, parent.id)
    assert (
        first.input["reassess"] is True and first.input["completeness"]["coverage"] == "unverified"
    )
    out = step_output(world, principal, first)
    assert (
        out["complete"] is False
        and out["coverage"] == "unverified"
        and "no plan recorded" in out["reasons"][0]
    )
    assert (
        "[Coverage not verified" in agent_messages(world, principal, cid)[-1]
    )  # one finished worker is not "complete"


def test_a_late_plan_cannot_vouch_for_work_that_was_never_planned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.lead = one_call("Social Media Agent", None, "Posts")

    def reassess(o: Ops, r: ModelRequest, prompt: str) -> ModelResponse | None:
        if "Planned" in prompt:
            return None
        ids = o.roster(r)
        plan = use(
            "plan_work",
            objective="rest",
            subtasks=[{"id": "s2", "title": "Market", "agent_id": ids["Research Agent"]}],
        )
        return reply("Now the rest", (plan, delegate(ids["Research Agent"], "s2", "Market")))

    brain.reassess = reassess
    world, principal, _ = setup(monkeypatch, brain)
    run(world, principal)
    parent, _ = children_of(world, principal)
    first = synth_of(world, principal, parent.id)
    final = synth_of(world, principal, first.id)
    state = final.input["completeness"]
    assert (
        state["unresolved"] == [] and len(final.input["references"]) == 2
    )  # both pieces of work are on record
    assert (
        state["coverage"] == "unverified" and state["complete"] is False
    )  # the earlier, unplanned work is unverified


def test_the_lead_sees_failed_timed_out_cancelled_and_empty_workers_as_structured_results() -> None:
    from app.execution.delegation import synthesis_prompt

    kids = [
        ChildResult("A", "Ok", TaskStatus.COMPLETED, "fine", None, "1", "s1"),
        ChildResult("B", "Bad", TaskStatus.FAILED, None, "provider_rejected", "2", "s2"),
        ChildResult("C", "Slow", TaskStatus.CANCELLED, None, None, "3", "s3", timed_out=True),
        ChildResult("D", "Gone", TaskStatus.CANCELLED, None, None, "4", "s4"),
        ChildResult("E", "Blank", TaskStatus.COMPLETED, "", None, "5", "s5"),
    ]
    prompt = synthesis_prompt(
        "goal", "", kids, reassess=True, coverage_unverified=True, stopped="turn_limit"
    )
    for expected in (
        "[completed]\nfine",
        "FAILED: provider_rejected",
        "TIMED OUT and was cancelled",
        "was CANCELLED",
        "finished but produced no text",
        "cannot verify that the results above cover the WHOLE request",
        "stopped early (the turn limit)",
        "pass its ref as retry_of",
    ):
        assert expected.replace("\\n", "\n") in prompt, expected
    state, _ = completeness(kids, plan_verified=True)
    assert [u["why"] for u in state["unresolved"]] == [
        "failed",
        "timed_out",
        "cancelled",
        "no_result",
    ]  # nothing swallowed


def test_a_lead_that_keeps_delegating_stops_at_the_turn_limit_and_the_result_is_never_complete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    count = {"n": 0}

    def endless(o: Ops, r: ModelRequest) -> ModelResponse:
        count["n"] += 1
        return reply(
            "more",
            (
                use(
                    "delegate_task",
                    agent_id=o.roster(r)["Social Media Agent"],
                    title=f"J{count['n']}",
                    instructions=f"Do J{count['n']}",
                ),
            ),
        )

    brain.lead = brain.follow_up = endless
    world, principal, cid = setup(monkeypatch, brain)
    policy = world.runner._delegation
    assert policy is not None
    world.runner._delegation = dataclasses.replace(policy, lead_min_turns=2, max_children=5)
    run(world, principal)
    parent, _ = children_of(world, principal)
    out = step_output(world, principal, parent)
    assert (
        out["stopped"] == "turn_limit"
        and out["turns"] == 4  # the step's own max_turns (4) is the floor the policy can only raise
        and len(all_children(world, principal)) == 4
    )  # bounded, work kept
    final = synth_of(world, principal, parent.id)
    assert (
        final.input["completeness"]["stopped"] == "turn_limit"
        and final.input["completeness"]["complete"] is False
    )
    assert "turn limit" in " ".join(final.input["completeness"]["reasons"])
    assert (
        "stopped early" in agent_messages(world, principal, cid)[-1]
        or "Coverage not verified" in agent_messages(world, principal, cid)[-1]
    )


def test_the_delegation_count_and_correction_limits_still_bound_a_lead(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.lead = brain.follow_up = lambda o, r: reply(
        "more", (delegate(o.roster(r)["Social Media Agent"], "x", f"Job {len(r.turns)}"),)
    )
    world, principal, _ = setup(monkeypatch, brain)
    policy = world.runner._delegation
    assert policy is not None
    world.runner._delegation = dataclasses.replace(policy, max_children=2, lead_min_turns=8)
    run(world, principal)
    parent, _ = children_of(world, principal)
    out = step_output(world, principal, parent)
    assert (
        len(all_children(world, principal)) == 1 or len(all_children(world, principal)) == 2
    )  # never above the cap
    assert out["stopped"] in ("correction_limit", "turn_limit") or "stopped" not in out
    assert "child_limit" in out.get("escalation_denied", []) or "already_delegated" in out.get(
        "escalation_denied", []
    )


# ------------------------------------------------------------------ a plan that nobody executed, and the 8-turn limit


def plan_only(o: Ops, r: ModelRequest) -> ModelResponse:
    a, b, plan = two_independent(o, r)
    return reply("Here is my plan.", (plan,))  # a plan is recorded, nothing is delegated


def test_a_plan_with_zero_delegations_gets_a_reassessment_and_an_honest_outcome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.lead = plan_only
    brain.follow_up = lambda o, r: reply("The plan is ready.")  # the Lead stops after planning
    world, principal, cid = setup(monkeypatch, brain)
    run(world, principal)
    parent, kids = children_of(world, principal)
    assert kids == [] and step_output(world, principal, parent)["plan_created"] is True
    assert parent.output == {
        "steps_run": 1,
        "coordination": "plan_without_delegation",
    }  # recorded on the task itself
    first = synth_of(world, principal, parent.id)  # the plan was NOT silently dropped
    state = first.input["completeness"]
    assert (
        first.input["reassess"] is True and state["complete"] is False and state["not_started"] == 2
    )
    assert state["coverage"] == "verified" and first.input["references"] == []
    prompt = next(
        r.turns[0].text for r in brain.requests if r.turns[0].text.startswith("Work you delegated")
    )
    assert (
        "Nothing was delegated" in prompt
        and "s1: Posts (its delegation was refused or never made)" in prompt
    )
    out = step_output(
        world, principal, first
    )  # the default reassessment answers without delegating
    assert out["complete"] is False and "2 planned step(s) never started" in out["text"]
    assert "[Not complete" in agent_messages(world, principal, cid)[-1]  # an honest final outcome
    assert (
        len([t for t in world.tasks.list_tasks(principal, limit=100) if "synthesis_of" in t.input])
        == 1
    )  # no loop


def test_a_reassessment_can_execute_a_plan_that_was_never_delegated_and_then_it_completes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.lead = plan_only
    brain.follow_up = lambda o, r: reply("The plan is ready.")

    def reassess(o: Ops, r: ModelRequest, prompt: str) -> ModelResponse | None:
        if "Nothing was delegated" not in prompt:
            return None
        ids = o.roster(r)
        return reply(
            "Executing the plan",
            (
                delegate(ids["Social Media Agent"], "s1", "Posts"),
                delegate(ids["Research Agent"], "s2", "Market"),
            ),
        )

    brain.reassess = reassess
    world, principal, cid = setup(monkeypatch, brain)
    run(world, principal)
    parent, _ = children_of(world, principal)
    first = synth_of(world, principal, parent.id)
    final = synth_of(world, principal, first.id)
    assert (
        sorted(final.input["delegated_subtasks"]) == ["s1", "s2"]
        and len(all_children(world, principal)) == 2
    )
    assert (
        final.input["completeness"]["complete"] is True
        and final.input["completeness"]["coverage"] == "verified"
    )
    assert (
        step_output(world, principal, final)["complete"] is True
        and "[Not complete" not in agent_messages(world, principal, cid)[-1]
    )


def test_no_plan_and_no_delegation_is_a_direct_answer_that_never_claims_completion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.lead = lambda o, r: reply("Four.")
    world, principal, cid = setup(monkeypatch, brain)
    run(world, principal)
    parent = next(t for t in world.tasks.list_tasks(principal, limit=50) if t.conversation_id)
    out = step_output(world, principal, parent)
    assert (
        out.get("complete") is not True
        and "plan_created" not in out
        and parent.output == {"steps_run": 1}
    )
    assert [
        t
        for t in world.tasks.list_tasks(principal, limit=50)
        if "synthesis_of" in t.input or t.parent_task_id
    ] == []
    assert not any(
        t.input.get("completeness", {}).get("complete")
        for t in world.tasks.list_tasks(principal, limit=50)
    )
    assert agent_messages(world, principal, cid) == ["Four."]  # no claim, so no note either


def test_a_fully_delegated_and_completed_single_subtask_plan_is_complete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()

    def lead(o: Ops, r: ModelRequest) -> ModelResponse:
        a = o.roster(r)["Social Media Agent"]
        plan = use(
            "plan_work",
            objective="one thing",
            subtasks=[{"id": "s1", "title": "Posts", "agent_id": a}],
        )
        return reply("Go", (plan, delegate(a, "s1", "Posts")))

    brain.lead = lead
    brain.follow_up = lambda o, r: reply("Delegated.")
    world, principal, cid = setup(monkeypatch, brain)
    run(world, principal)
    parent, _ = children_of(world, principal)
    final = synth_of(world, principal, parent.id)
    assert final.input["reassess"] is False  # nothing left to reassess
    state = final.input["completeness"]
    assert (
        state["complete"] is True
        and state["coverage"] == "verified"
        and state["reasons"] == []
        and state["not_started"] == 0
    )
    assert (
        step_output(world, principal, final)["complete"] is True
        and "[Not complete" not in agent_messages(world, principal, cid)[-1]
    )


def test_a_multi_subtask_plan_with_one_missing_or_unfinished_subtask_stays_incomplete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # (a) s2 is never delegated
    brain = Ops()

    def lead(o: Ops, r: ModelRequest) -> ModelResponse:
        a, _, plan = two_independent(o, r)
        return reply("Go", (plan, delegate(a, "s1", "Posts")))

    brain.lead = lead
    brain.follow_up = lambda o, r: reply("Done.")
    world, principal, _ = setup(monkeypatch, brain)
    run(world, principal)
    parent, _ = children_of(world, principal)
    first = synth_of(world, principal, parent.id)  # the reassessment answers without delegating s2
    assert (
        first.input["completeness"]["complete"] is False
        and first.input["completeness"]["not_started"] == 1
    )
    assert step_output(world, principal, first)["complete"] is False

    # (b) s2 is delegated but its worker fails
    brain2 = Ops()
    brain2.fail_on = {"Do Market"}

    def lead2(o: Ops, r: ModelRequest) -> ModelResponse:
        a, b, plan = two_independent(o, r)
        return reply("Go", (plan, delegate(a, "s1", "Posts"), delegate(b, "s2", "Market")))

    brain2.lead = lead2
    brain2.follow_up = lambda o, r: reply("Delegated both.")
    world2, principal2, _ = setup(monkeypatch, brain2)
    run(world2, principal2)
    parent2, _ = children_of(world2, principal2)
    state = synth_of(world2, principal2, parent2.id).input["completeness"]
    assert (
        state["complete"] is False
        and [u["key"] for u in state["unresolved"]] == ["s2"]
        and state["coverage"] == "verified"
    )


def test_reaching_the_eight_turn_limit_keeps_every_worker_result_and_is_never_complete_without_coverage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.llm.contracts import MAX_TURNS

    assert MAX_TURNS == 8
    brain = Ops()
    count = {"n": 0}

    def endless(o: Ops, r: ModelRequest) -> ModelResponse:
        count["n"] += 1
        return reply(
            "more",
            (
                use(
                    "delegate_task",
                    agent_id=o.roster(r)["Social Media Agent"],
                    title=f"J{count['n']}",
                    instructions=f"Do J{count['n']}",
                ),
            ),
        )

    brain.lead = brain.follow_up = endless
    world, principal, cid = setup(monkeypatch, brain)
    policy = world.runner._delegation
    assert policy is not None and policy.lead_min_turns == 8
    world.runner._delegation = dataclasses.replace(policy, max_children=8)
    run(world, principal)
    parent, _ = children_of(world, principal)
    out = step_output(world, principal, parent)
    kids = all_children(world, principal)
    assert (
        out["turns"] == 8 and out["stopped"] == "turn_limit" and len(kids) == 8
    )  # bounded at the global cap
    assert all(
        k.status is TaskStatus.COMPLETED for k in kids
    )  # every result of the workers was preserved
    first = synth_of(world, principal, parent.id)
    prompt = next(
        r.turns[0].text for r in brain.requests if r.turns[0].text.startswith("Work you delegated")
    )
    assert (
        all(f"RESULT[Do J{n}]" in prompt for n in range(1, 9))
        and "stopped early (the turn limit)" in prompt
    )
    state = first.input["completeness"]
    assert (
        state["complete"] is False
        and state["coverage"] == "unverified"
        and state["stopped"] == "turn_limit"
    )
    assert "turn limit" in " ".join(state["reasons"]) and first.input["reassess"] is True
    later = [
        t
        for t in world.tasks.list_tasks(principal, limit=200)
        if t.input.get("synthesis_of") == str(first.id)
    ]
    final = later[0] if later else first
    assert step_output(world, principal, final)["complete"] is False
    assert "[" in agent_messages(world, principal, cid)[-1]  # the note the reader sees


def test_the_turn_limit_with_a_plan_still_counts_the_undelegated_subtask_as_unstarted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    count = {"n": 0}

    def lead(o: Ops, r: ModelRequest) -> ModelResponse:
        a = o.roster(r)["Social Media Agent"]
        subtasks = [{"id": f"s{i}", "title": f"J{i}", "agent_id": a} for i in range(1, 9)]
        return reply("Plan", (use("plan_work", objective="eight things", subtasks=subtasks),))

    def follow_up(o: Ops, r: ModelRequest) -> ModelResponse:
        count["n"] += 1
        return reply(
            "next",
            (delegate(o.roster(r)["Social Media Agent"], f"s{count['n']}", f"J{count['n']}"),),
        )

    brain.lead, brain.follow_up = lead, follow_up
    world, principal, _ = setup(monkeypatch, brain)
    policy = world.runner._delegation
    assert policy is not None
    world.runner._delegation = dataclasses.replace(policy, max_children=8)
    run(world, principal)
    parent, _ = children_of(world, principal)
    out = step_output(world, principal, parent)
    assert (
        out["turns"] == 8
        and out["stopped"] == "turn_limit"
        and len(all_children(world, principal)) == 7
    )  # the plan took a turn
    state = synth_of(world, principal, parent.id).input["completeness"]
    assert (
        state["coverage"] == "verified" and state["not_started"] == 1 and state["complete"] is False
    )


# ------------------------------------------------------------------ scenario 3 recovery gaps: goal, retry refs, final failure, refusal hints


REQUEST = "Plan a launch carousel"  # the text chat() sends


def refs_in(prompt: str) -> list[str]:
    return re.findall(r"\(ref ([0-9a-f-]{36})\)", prompt)


def goal_block(prompt: str) -> str:
    """The user's request as a consolidation prompt shows it (up to the next section of the prompt)."""
    after = prompt.split("The user's request:\n", 1)[1]
    return re.split(
        r"\n(?:Constraints to respect|What you said when delegating|Results, exactly)",
        after,
        maxsplit=1,
    )[0]


def test_the_original_goal_is_carried_through_nested_reassessment_and_every_round_keeps_all_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.fail_on = {"Do first"}
    brain.lead = one_call("Social Media Agent", None, "first")
    seen: list[str] = []

    def reassess(o: Ops, r: ModelRequest, prompt: str) -> ModelResponse | None:
        seen.append(prompt)
        if len(seen) == 1:  # round 1: redo the failed work as new work
            ids = o.roster(r)
            return reply(
                "again",
                (
                    use(
                        "delegate_task",
                        agent_id=ids["Research Agent"],
                        title="second",
                        instructions="Do second",
                        retry_of=refs_in(prompt)[0],
                    ),
                ),
            )
        return reply("Redone.")  # its closing reply

    brain.reassess = reassess
    world, principal, _ = setup(monkeypatch, brain)
    run(world, principal)
    parent, _ = children_of(world, principal)
    first = synth_of(world, principal, parent.id)
    second = synth_of(world, principal, first.id)
    assert first.input["goal"] == second.input["goal"] and first.input["goal"].startswith(REQUEST)
    prompts = [
        r.turns[0].text for r in brain.requests if r.turns[0].text.startswith("Work you delegated")
    ]
    assert len(prompts) >= 3 and all(
        goal_block(x) == first.input["goal"] for x in prompts
    )  # the SAME request every round
    assert all(
        "Work you delegated" not in goal_block(x) for x in prompts
    )  # never a previous consolidation prompt
    assert (
        "RESULT[Do second]" in prompts[-1] and "[failed]" in prompts[-1]
    )  # the earlier round's work is listed too
    assert len(second.input["references"]) == 2


def test_a_retry_resolves_exactly_the_failed_work_it_names_whatever_it_is_called(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.fail_on = {"Do X", "Do Y"}

    def lead(o: Ops, r: ModelRequest) -> ModelResponse:
        ids = o.roster(r)
        return reply(
            "go",
            (
                use(
                    "delegate_task",
                    agent_id=ids["Social Media Agent"],
                    title="X",
                    instructions="Do X",
                ),
                use(
                    "delegate_task", agent_id=ids["Research Agent"], title="Y", instructions="Do Y"
                ),
            ),
        )

    outcomes: list[str] = []

    def reassess(o: Ops, r: ModelRequest, prompt: str) -> ModelResponse | None:
        if "(ref" not in prompt or outcomes:
            return None
        ids = o.roster(r)
        by_title = dict(re.findall(r"\d\. [A-Za-z ]+: (X|Y) \(ref ([0-9a-f-]{36})\)", prompt))
        outcomes.append("sent")
        return reply(
            "retry",
            (
                use(
                    "delegate_task",
                    agent_id=ids["Social Media Agent"],
                    title="Brand new wording",
                    instructions="Handle X differently",
                    retry_of=by_title["X"],
                ),
                use(
                    "delegate_task",
                    agent_id=ids["Research Agent"],
                    title="Another",
                    instructions="Something",
                    retry_of=str(UUID(int=5)),
                ),  # not a ref of this chain
                use(
                    "delegate_task",
                    agent_id=ids["Research Agent"],
                    title="Another",
                    instructions="Something",
                    retry_of=by_title["X"] if False else "not-a-uuid",
                ),
            ),
        )

    brain.lead, brain.reassess = lead, reassess
    world, principal, _ = setup(monkeypatch, brain)
    run(world, principal)
    parent, kids = children_of(world, principal)
    first = synth_of(world, principal, parent.id)
    failed = {k.title: k for k in kids}
    final = synth_of(world, principal, first.id)
    state = final.input["completeness"]
    assert [u["label"] for u in state["unresolved"]] == [
        "Y"
    ]  # X was redone; the unrelated failure Y was NOT resolved
    assert state["complete"] is False and state["unresolved"][0]["child_id"] == str(failed["Y"].id)
    retry = next(t for t in all_children(world, principal) if t.title == "Brand new wording")
    assert retry.input["delegation"]["retry_of"] == str(
        failed["X"].id
    )  # auditable on the task itself
    assert [r["status"] for r in final.input["references"]] == [
        "failed",
        "failed",
        "completed",
    ]  # nothing is erased
    out = step_output(world, principal, first)
    assert out["escalation_denied"] == [
        "unknown_retry_target",
        "invalid_request",
    ]  # both bad refs were refused
    assert len(all_children(world, principal)) == 3


def test_the_refusals_name_the_valid_planned_subtask_ids_and_the_retryable_refs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    shown: list[str] = []

    def lead(o: Ops, r: ModelRequest) -> ModelResponse:
        a, b, plan = two_independent(o, r)
        return reply(
            "go", (plan, use("delegate_task", agent_id=a, title="Posts", instructions="Do posts"))
        )  # no subtask_id

    def follow_up(o: Ops, r: ModelRequest) -> ModelResponse:
        shown.extend(t.text for t in r.turns if t.role == "tool" and t.is_error)
        a, b, _ = two_independent(o, r)
        if len(shown) == 1:  # claim s1, then break the rules again with the wrong agent for s2
            return reply("fix", (delegate(a, "s1", "Posts"), delegate(a, "s2", "Market")))
        return reply("ok")

    brain.lead, brain.follow_up = lead, follow_up
    world, principal, _ = setup(monkeypatch, brain)
    run(world, principal)
    assert (
        "Planned subtasks you can delegate now: s1 (agent_id" in shown[0]
        and "s2 (agent_id" in shown[0]
    )
    second = [t for t in shown if "plan_agent_mismatch" in t][0]
    assert (
        "s2 (agent_id" in second and "s1 (agent_id" not in second
    )  # s1 was claimed in the same turn
    from app.execution.delegation import refusal_text

    assert refusal_text("delegation", "unplanned_delegation").endswith(
        "with their subtask_id."
    )  # no values known: no extra text
    parent, _ = children_of(world, principal)
    assert "plan_agent_mismatch" in step_output(world, principal, parent)["escalation_denied"]


def test_a_final_consolidation_that_fails_leaves_an_honest_incomplete_outcome_with_every_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.fail_on = {"Do first"}
    brain.lead = one_call("Social Media Agent", None, "first")

    def reassess(o: Ops, r: ModelRequest, prompt: str) -> ModelResponse | None:
        if len(r.turns) > 1:
            return reply("Redone.")
        ids = o.roster(r)
        return reply(
            "again",
            (
                use(
                    "delegate_task",
                    agent_id=ids["Research Agent"],
                    title="again",
                    instructions="Do again",
                    retry_of=refs_in(prompt)[0],
                ),
            ),
        )

    brain.reassess = reassess
    brain.fail_final = (
        True  # the final consolidation raises: the scenario-3 path (the cap hit that one)
    )
    world, principal, cid = setup(monkeypatch, brain)
    run(world, principal)
    parent, _ = children_of(world, principal)
    first = synth_of(world, principal, parent.id)
    final = synth_of(world, principal, first.id)
    assert final.status is TaskStatus.FAILED and final.error_code == "provider_rejected"
    last = agent_messages(world, principal, cid)[-1]
    assert last.startswith(
        "I could not write the final combined answer (provider_rejected)"
    )  # not only an interim message
    assert (
        "RESULT[Do again]" in last and "[failed: no result]" in last
    )  # finished work is kept, failed work is named
    assert "[Coverage not verified" in last  # and the status is stated, never "complete"
    assert (
        first.input["completeness"]["complete"] is False
        and final.input["completeness"]["complete"] is False
    )


def test_a_failed_final_consolidation_of_a_verified_plan_does_not_invent_a_result_or_a_gap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.fail_final = True

    def lead(o: Ops, r: ModelRequest) -> ModelResponse:
        a = o.roster(r)["Social Media Agent"]
        plan = use(
            "plan_work",
            objective="one thing",
            subtasks=[{"id": "s1", "title": "Posts", "agent_id": a}],
        )
        return reply("Go", (plan, delegate(a, "s1", "Posts")))

    brain.lead = lead
    brain.follow_up = lambda o, r: reply("Delegated.")
    world, principal, cid = setup(monkeypatch, brain)
    run(world, principal)
    parent, _ = children_of(world, principal)
    assert synth_of(world, principal, parent.id).status is TaskStatus.FAILED
    last = agent_messages(world, principal, cid)[-1]
    assert (
        "RESULT[Do Posts]" in last
        and "coverage is verified, but the combined answer is missing" in last
    )
    assert (
        "[Not complete" not in last and "[Coverage not verified" not in last
    )  # the state is verified and finished: said plainly


def test_the_scenario_three_path_replayed_offline_keeps_the_goal_the_results_and_an_honest_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.fail_on = {"Do the posts"}  # the first, single worker fails
    brain.lead = one_call("Social Media Agent", None, "the posts")
    step = {"n": 0}

    def reassess(o: Ops, r: ModelRequest, prompt: str) -> ModelResponse | None:
        step["n"] += 1
        a, b, plan = two_independent(o, r)
        if (
            step["n"] == 1
        ):  # plan, then delegate WITHOUT a subtask id: refused (as the live model did)
            return reply(
                "Re-planning",
                (plan, use("delegate_task", agent_id=a, title="Posts", instructions="Do posts")),
            )
        if step["n"] == 2:  # corrected with the ids the refusal listed
            return reply("Fixed", (delegate(a, "s1", "Posts"), delegate(b, "s2", "Market")))
        return reply("Both delegated.")

    brain.reassess = reassess
    world, principal, cid = setup(monkeypatch, brain)
    run(world, principal)
    parent, _ = children_of(world, principal)
    first = synth_of(world, principal, parent.id)
    final = synth_of(world, principal, first.id)
    out = step_output(world, principal, first)
    assert out["escalation_denied"] == ["unplanned_delegation"]  # refused once, then corrected
    refusal = next(
        t.text for r in brain.requests for t in r.turns if t.role == "tool" and "refused" in t.text
    )
    assert (
        "Planned subtasks you can delegate now: s1 (agent_id" in refusal
        and "s2 (agent_id" in refusal
    )
    prompts = [
        r.turns[0].text for r in brain.requests if r.turns[0].text.startswith("Work you delegated")
    ]
    assert all(goal_block(x).startswith(REQUEST) for x in prompts)  # the goal survives every round
    answer = agent_messages(world, principal, cid)[-1]
    assert (
        "RESULT[Do Posts]" in answer and "RESULT[Do Market]" in answer and "[failed]" in answer
    )  # every round is listed
    state = final.input["completeness"]
    assert (
        state["complete"] is False and state["coverage"] == "unverified"
    )  # the first failure was never named in retry_of
    assert [u["label"] for u in state["unresolved"]] == [
        "the posts"
    ]  # only the failed first worker is open
    assert "[Coverage not verified" in answer or "[Not complete" in answer


# ------------------------------------------------------------------ retry paths: what a retry may name, and what it resolves


def test_a_retry_may_name_failed_work_of_the_chain_but_never_completed_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.fail_on = {"Do X"}
    brain.lead = lambda o, r: reply(
        "go",
        tuple(
            use("delegate_task", agent_id=o.roster(r)[agent], title=name, instructions=f"Do {name}")
            for agent, name in (("Social Media Agent", "X"), ("Research Agent", "Y"))
        ),
    )
    held: dict[str, Any] = {}

    def reassess(o: Ops, r: ModelRequest, prompt: str) -> ModelResponse | None:
        if len(r.turns) > 1:
            return reply("ok")  # the Lead's closing turn after its tool results
        kids = {k.title: str(k.id) for k in all_children(held["world"], held["principal"])}
        agent = o.roster(r)["Research Agent"]
        return reply(
            "redo",
            tuple(
                use(
                    "delegate_task",
                    agent_id=agent,
                    title=title,
                    instructions=text,
                    retry_of=kids[named],
                )
                for title, text, named in (
                    ("X again", "Handle X another way", "X"),  # failed: a valid retry target
                    ("Y again", "Redo Y", "Y"),  # completed: never a retry target
                )
            ),
        )

    brain.reassess = reassess
    world, principal, _ = setup(monkeypatch, brain)
    held.update(world=world, principal=principal)
    run(world, principal)
    parent, _ = children_of(world, principal)
    first = synth_of(world, principal, parent.id)
    assert step_output(world, principal, first)["escalation_denied"] == ["unknown_retry_target"]
    assert sorted(t.title for t in all_children(world, principal)) == ["X", "X again", "Y"]
    assert synth_of(world, principal, first.id).input["completeness"]["unresolved"] == []


def test_only_unresolved_failed_work_of_the_chain_is_retryable() -> None:
    from types import SimpleNamespace

    from app.execution.runner import TaskRunner

    failed = ChildResult("B", "Check", TaskStatus.FAILED, None, "boom", "c2")
    state, refs = completeness([failed], plan_verified=True)
    chain = SimpleNamespace(input={"completeness": state})
    assert TaskRunner._retryable(chain) == {"c2"}  # type: ignore[arg-type]
    redo = ChildResult("B", "Again", TaskStatus.COMPLETED, "ok", None, "c3", retry_of="c2")
    after, _ = completeness(
        [redo], prior_refs=refs, prior_unresolved=state["unresolved"], plan_verified=True
    )
    assert TaskRunner._retryable(SimpleNamespace(input={"completeness": after})) == set()  # type: ignore[arg-type]
    assert TaskRunner._retryable(SimpleNamespace(input={})) == set()  # type: ignore[arg-type]  # no state yet


def test_a_timed_out_or_cancelled_worker_is_resolved_by_a_retry_that_names_it() -> None:
    timed = ChildResult("A", "Slow", TaskStatus.CANCELLED, None, None, "c1", timed_out=True)
    state, refs = completeness([timed], plan_verified=True)
    assert [u["why"] for u in state["unresolved"]] == ["timed_out"]
    redo = ChildResult("A", "Quicker", TaskStatus.COMPLETED, "ok", None, "c2", retry_of="c1")
    after, _ = completeness(
        [redo], prior_refs=refs, prior_unresolved=state["unresolved"], plan_verified=True
    )
    assert after["complete"] is True and after["unresolved"] == []


def test_redoing_any_attempt_of_the_same_work_resolves_every_attempt_of_it() -> None:
    first = ChildResult("B", "Check", TaskStatus.FAILED, None, "boom", "c2")
    s1, r1 = completeness([first], plan_verified=True)
    second = ChildResult("B", "Again", TaskStatus.FAILED, None, "boom", "c3", retry_of="c2")
    s2, r2 = completeness(
        [second], prior_refs=r1, prior_unresolved=s1["unresolved"], plan_verified=True
    )
    assert [u["child_id"] for u in s2["unresolved"]] == ["c2", "c3"]
    for named in ("c3", "c2"):  # a success naming the failed retry, or the original, redoes both
        done = ChildResult("B", "Third", TaskStatus.COMPLETED, "ok", None, "c4", retry_of=named)
        after, _ = completeness(
            [done], prior_refs=r2, prior_unresolved=s2["unresolved"], plan_verified=True
        )
        assert after["unresolved"] == [] and after["complete"] is True, named
    unrelated = ChildResult("C", "Other", TaskStatus.FAILED, None, "boom", "c5")
    s3, r3 = completeness(
        [unrelated], prior_refs=r2, prior_unresolved=s2["unresolved"], plan_verified=True
    )
    done = ChildResult("B", "Third", TaskStatus.COMPLETED, "ok", None, "c6", retry_of="c2")
    after, _ = completeness(
        [done], prior_refs=r3, prior_unresolved=s3["unresolved"], plan_verified=True
    )
    assert [u["child_id"] for u in after["unresolved"]] == ["c5"]  # other failures stay open


def test_a_retry_chain_of_three_generations_is_one_piece_of_work_whichever_attempt_is_redone() -> (
    None
):
    first = ChildResult("B", "Check", TaskStatus.FAILED, None, "boom", "c2")
    state, refs = completeness([first], plan_verified=True)
    for ref, prior in (("c3", "c2"), ("c4", "c3")):  # each retry fails too
        again = ChildResult("B", "Again", TaskStatus.FAILED, None, "boom", ref, retry_of=prior)
        state, refs = completeness(
            [again], prior_refs=refs, prior_unresolved=state["unresolved"], plan_verified=True
        )
    assert [(u["child_id"], u.get("retry_of")) for u in state["unresolved"]] == [
        ("c2", None),
        ("c3", "c2"),
        ("c4", "c3"),
    ]  # no failed attempt marks the work complete
    for named in ("c2", "c3", "c4"):
        done = ChildResult("B", "Last", TaskStatus.COMPLETED, "ok", None, "c5", retry_of=named)
        after, _ = completeness(
            [done], prior_refs=refs, prior_unresolved=state["unresolved"], plan_verified=True
        )
        assert after["unresolved"] == [] and after["complete"] is True, named
    other = ChildResult("Q", "Other", TaskStatus.FAILED, None, "boom", "c9")
    state2, refs2 = completeness(
        [other], prior_refs=refs, prior_unresolved=state["unresolved"], plan_verified=True
    )
    done = ChildResult("B", "Last", TaskStatus.COMPLETED, "ok", None, "c10", retry_of="c4")
    after, _ = completeness(
        [done], prior_refs=refs2, prior_unresolved=state2["unresolved"], plan_verified=True
    )
    assert [u["child_id"] for u in after["unresolved"]] == ["c9"]  # unrelated work stays open


def test_a_cancelled_worker_and_a_planned_subtask_redone_by_a_new_worker_resolve_every_attempt() -> (
    None
):
    cancelled = ChildResult("A", "Stopped", TaskStatus.CANCELLED, None, None, "c1")
    state, refs = completeness([cancelled], plan_verified=True)
    assert [u["why"] for u in state["unresolved"]] == ["cancelled"]
    redo = ChildResult("A", "Again", TaskStatus.COMPLETED, "ok", None, "c2", retry_of="c1")
    assert (
        completeness(
            [redo], prior_refs=refs, prior_unresolved=state["unresolved"], plan_verified=True
        )[0]["unresolved"]
        == []
    )
    # a planned subtask (keyed by its id) failed, its retry (keyed by its own ref) failed too, and a
    # later worker then finishes the SAME planned subtask: both attempts are resolved
    planned = ChildResult("S", "Posts", TaskStatus.FAILED, None, "boom", "c3", subtask_id="s1")
    s1, r1 = completeness([planned], plan_verified=True)
    retry = ChildResult("S", "Posts 2", TaskStatus.FAILED, None, "boom", "c4", retry_of="c3")
    s2, r2 = completeness(
        [retry], prior_refs=r1, prior_unresolved=s1["unresolved"], plan_verified=True
    )
    assert [u["key"] for u in s2["unresolved"]] == ["s1", "c4"]
    done = ChildResult("S", "Posts 3", TaskStatus.COMPLETED, "ok", None, "c5", subtask_id="s1")
    after, _ = completeness(
        [done], prior_refs=r2, prior_unresolved=s2["unresolved"], plan_verified=True
    )
    assert after["unresolved"] == [] and after["complete"] is True


def test_a_retry_cannot_name_failed_work_of_another_chain(monkeypatch: pytest.MonkeyPatch) -> None:
    brain = Ops()
    brain.fail_on = {"Do X", "Do W"}

    def lead(o: Ops, r: ModelRequest) -> ModelResponse:
        name = "W" if "Other request" in r.turns[0].text else "X"
        return reply(
            "go",
            (
                use(
                    "delegate_task",
                    agent_id=o.roster(r)["Social Media Agent"],
                    title=name,
                    instructions=f"Do {name}",
                ),
            ),
        )

    held: dict[str, Any] = {}

    def reassess(o: Ops, r: ModelRequest, prompt: str) -> ModelResponse | None:
        if "Other request" not in prompt:
            return None  # chain A: the default reassessment
        if len(r.turns) > 1:
            return reply("ok")
        kids = {k.title: str(k.id) for k in all_children(held["world"], held["principal"])}
        agent = o.roster(r)["Research Agent"]
        return reply(
            "redo",
            tuple(
                use(
                    "delegate_task",
                    agent_id=agent,
                    title=title,
                    instructions=text,
                    retry_of=kids[named],
                )
                for title, text, named in (
                    ("Borrowed", "Handle X", "X"),  # a real failed worker, but of chain A
                    ("W again", "Handle W", "W"),  # this chain's own failed worker
                )
            ),
        )

    brain.lead, brain.reassess = lead, reassess
    world, principal, _ = setup(monkeypatch, brain)
    held.update(world=world, principal=principal)
    run(world, principal)  # chain A: X fails and is never retried
    chat(world, "Other request")
    run(world, principal)
    rounds = [
        t
        for t in world.tasks.list_tasks(principal, limit=200)
        if t.input.get("round") == 1 and str(t.input.get("goal", "")).startswith("Other request")
    ]
    assert len(rounds) == 1
    assert step_output(world, principal, rounds[0])["escalation_denied"] == ["unknown_retry_target"]
    titles = sorted(t.title for t in all_children(world, principal))
    assert "Borrowed" not in titles and "W again" in titles


def test_a_planned_subtask_retried_across_three_rounds_leaves_no_attempt_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.fail_on = {
        "Do Posts"
    }  # the planned worker AND its first retry (their instructions start so)
    brain.lead = lambda o, r: reply(
        "go",
        (
            (plan := two_independent(o, r))[2],
            delegate(plan[0], "s1", "Posts"),
            delegate(plan[1], "s2", "Market"),
        ),
    )
    held: dict[str, Any] = {}

    def reassess(o: Ops, r: ModelRequest, prompt: str) -> ModelResponse | None:
        if len(r.turns) > 1:
            return reply("ok")
        kids = {k.title: str(k.id) for k in all_children(held["world"], held["principal"])}
        agent = o.roster(r)["Social Media Agent"]
        if (
            "Posts retry" not in kids
        ):  # round 1: redo the failed worker (a plan exists: with its subtask id)
            return reply("retry", (delegate(agent, "s1", "Posts retry", retry_of=kids["Posts"]),))
        return reply(  # round 2: the retry failed too; redo it, naming the failed retry
            "again",
            (delegate(agent, "s1", "Handle posts differently", retry_of=kids["Posts retry"]),),
        )

    brain.reassess = reassess
    world, principal, _ = setup(monkeypatch, brain)
    assert world.runner._delegation is not None
    world.runner._delegation = dataclasses.replace(world.runner._delegation, max_rounds=3)
    held.update(world=world, principal=principal)
    run(world, principal)
    states = {
        t.input["round"]: t.input["completeness"]
        for t in world.tasks.list_tasks(principal, limit=200)
        if "completeness" in t.input
    }
    assert sorted(states) == [1, 2, 3]
    assert [u["label"] for u in states[1]["unresolved"]] == ["Posts"]
    assert [u["label"] for u in states[2]["unresolved"]] == [
        "Posts retry"
    ]  # one open piece of work
    assert states[2]["unresolved"][0]["retry_of"] is not None
    assert states[3]["unresolved"] == []  # the third attempt finished it
    assert states[3]["total"] == 4 and states[3]["completed"] == 2  # nothing is erased
    named = [
        t.input.get("delegation", {}).get("retry_of")
        for t in all_children(world, principal)
        if t.title == "Handle posts differently"
    ]
    assert len(named) == 1 and named[0] is not None  # the redo names the failed retry's ref


def test_a_failed_final_consolidation_names_the_unrelated_failure_a_retry_did_not_resolve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Ops()
    brain.fail_on = {"Do X", "Do Y"}  # two unrelated workers fail; the retry's instructions differ
    brain.lead = lambda o, r: reply(
        "go",
        tuple(
            use("delegate_task", agent_id=o.roster(r)[agent], title=name, instructions=f"Do {name}")
            for agent, name in (("Social Media Agent", "X"), ("Research Agent", "Y"))
        ),
    )

    def reassess(o: Ops, r: ModelRequest, prompt: str) -> ModelResponse | None:
        if len(r.turns) > 1:
            return reply("ok")
        by_title = dict(re.findall(r"\d\. [A-Za-z ]+: (X|Y) \(ref ([0-9a-f-]{36})\)", prompt))
        return reply(
            "redo X only",
            (
                use(
                    "delegate_task",
                    agent_id=o.roster(r)["Research Agent"],
                    title="X again",
                    instructions="Handle X another way",
                    retry_of=by_title["X"],
                ),
            ),
        )

    brain.reassess = reassess
    brain.fail_final = True  # the final consolidation raises
    world, principal, cid = setup(monkeypatch, brain)
    run(world, principal)
    parent, kids = children_of(world, principal)
    first = synth_of(world, principal, parent.id)
    final = synth_of(world, principal, first.id)
    assert final.status is TaskStatus.FAILED and final.error_code == "provider_rejected"
    state = final.input["completeness"]
    failed = {k.title: str(k.id) for k in kids}
    assert [u["label"] for u in state["unresolved"]] == ["Y"]  # X was redone; Y was not touched
    assert state["unresolved"][0]["child_id"] == failed["Y"] and state["complete"] is False
    last = agent_messages(world, principal, cid)[-1]
    assert last.startswith("I could not write the final combined answer (provider_rejected)")
    assert "RESULT[Handle X another way]" in last  # the retry's finished work is kept
    assert "failed: Y" in last and "failed: X" not in last  # only the unresolved work is blamed
    assert "All delegated work finished" not in last  # and success is never claimed
