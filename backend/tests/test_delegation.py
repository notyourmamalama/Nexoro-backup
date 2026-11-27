# ruff: noqa: E501
"""Lead Agent delegation through the REAL task runner and services (in-memory repositories); only the
model provider is scripted. No network, no credentials."""

import dataclasses
import re
from typing import Any
from uuid import UUID

import pytest

from app.agents.models import AgentCreate, AgentUpdate
from app.core.security.contracts import TenantNotFoundError
from app.execution.intake import IntakeError, mode_of, submit_task
from app.llm.config import SUPPORTED_PROVIDERS
from app.llm.contracts import ModelError, ModelRequest, ModelResponse, ToolUse, Usage
from app.memory.models import ConversationCreate, TurnCreate
from app.skills.errors import ConflictError
from app.tasks.models import Task, TaskCancel, TaskStatus
from tests.orchestration_world import OrchestrationWorld

ENV = {"NVIDIA_API_KEY": "k-test", "NEXORO_LIVE_MODEL": "m"}
RESULT = "SPECIALIST RESULT: three slides"


def _reply(text: str = "", uses: tuple[ToolUse, ...] = ()) -> ModelResponse:
    return ModelResponse(
        text=text,
        tool_uses=uses,
        stop_reason="tool_use" if uses else "end_turn",
        usage=Usage(input_tokens=5, output_tokens=5),
        model="m",
    )


class Brain:
    """Decides from the request alone, like a model would: the Lead delegates to the named agent,
    a specialist answers or fails, a consolidation echoes what it was given."""

    name = "brain"

    def __init__(self) -> None:
        self.target = "Social Media Agent"
        self.target_id: str | None = None  # overrides the roster (to try a foreign id)
        self.twice = False
        self.fail: ModelError | None = None
        self.requests: list[ModelRequest] = []

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        prompt = request.turns[0].text
        tools = {t.name for t in request.tools}
        if prompt.startswith("Work you delegated has finished"):
            return _reply("CONSOLIDATED\n" + prompt)
        if "delegate_task" in tools:
            if len(request.turns) > 1:  # the Lead sees what became of its delegation
                queued = any(
                    '"status": "queued"' in t.text for t in request.turns if t.role == "tool"
                )
                return _reply(
                    "I am asking a specialist." if queued else "I could not delegate that."
                )
            found = re.search(rf"{self.target} \(id ([0-9a-f-]{{36}})", request.system)
            agent = self.target_id or (found.group(1) if found else "")
            uses = [ToolUse(id="w", name="list_workforce", input={})]
            for n in range(2 if self.twice else 1):
                uses.append(
                    ToolUse(
                        id=f"d{n}",
                        name="delegate_task",
                        input={
                            "agent_id": agent,
                            "title": f"Job {n}",
                            "instructions": f"Do job {n}",
                        },
                    )
                )
            return _reply("I am asking a specialist.", tuple(uses))
        if self.fail is not None:
            raise self.fail
        return _reply(RESULT)


def world_with(monkeypatch: pytest.MonkeyPatch, brain: Brain) -> OrchestrationWorld:
    monkeypatch.setitem(SUPPORTED_PROVIDERS, "nvidia", lambda key: brain)
    return OrchestrationWorld(ENV)


def chat(world: OrchestrationWorld, text: str = "Plan a launch carousel") -> tuple[Any, UUID]:
    principal = world.owner(world.orgs[0].tenant_id)
    lead = next(a for a in world.agents.list(principal) if a.name == "Lead Agent")
    cid = world.memory.create_conversation(
        principal, ConversationCreate(agent_id=lead.id, title="t")
    ).id
    world.turns.send_turn(principal, cid, TurnCreate(content=text), world.tier_aliases)
    return principal, cid


def drain(world: OrchestrationWorld, principal: Any, passes: int = 30) -> None:
    for _ in range(passes):
        if world.runner.run_once(principal, "test").outcome == "idle":
            return


def children_of(world: OrchestrationWorld, principal: Any) -> tuple[Task, list[Task]]:
    tasks = world.tasks.list_tasks(principal, limit=100)
    parent = next(
        t
        for t in tasks
        if t.parent_task_id is None
        and t.agent_id is not None
        and "synthesis_of" not in t.input
        and t.conversation_id
    )
    return parent, [t for t in tasks if t.parent_task_id == parent.id]


def agent_messages(world: OrchestrationWorld, principal: Any, cid: UUID) -> list[str]:
    msgs = sorted(world.memory.messages(principal, cid, 100, None), key=lambda m: m.seq)
    return [m.content for m in msgs if m.role.value == "agent"]


def test_lead_inspects_the_workforce_delegates_and_returns_a_consolidated_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Brain()
    world = world_with(monkeypatch, brain)
    principal, cid = chat(world)
    drain(world, principal)
    lead_system = brain.requests[0].system
    assert "Social Media Agent (id" in lead_system and "Research Agent (id" in lead_system
    assert "Lead Agent (id" not in lead_system  # never offered itself
    parent, kids = children_of(world, principal)
    assert len(kids) == 1 and kids[0].status is TaskStatus.COMPLETED and kids[0].depth == 1
    assert kids[0].parent_task_id == parent.id and kids[0].tool_scope == parent.tool_scope
    step = world.tasks.steps(principal, kids[0].id)[0]
    assert (
        step.output is not None and step.output["text"] == RESULT
    )  # the specialist's result is stored
    plan, final = agent_messages(world, principal, cid)
    assert plan == "I am asking a specialist."
    assert final.startswith("CONSOLIDATED") and RESULT in final
    drain(world, principal)  # nothing more happens: one consolidation only
    assert len(agent_messages(world, principal, cid)) == 2
    assert sum("synthesis_of" in t.input for t in world.tasks.list_tasks(principal, limit=100)) == 1


def test_a_failed_child_is_reported_never_invented(monkeypatch: pytest.MonkeyPatch) -> None:
    brain = Brain()
    brain.fail = ModelError("provider_rejected")
    world = world_with(monkeypatch, brain)
    principal, cid = chat(world)
    drain(world, principal)
    _, kids = children_of(world, principal)
    assert kids[0].status is TaskStatus.FAILED
    final = agent_messages(world, principal, cid)[-1]
    assert "FAILED" in final and "there is no result" in final and RESULT not in final


def test_a_cancelled_child_is_reported_and_never_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    brain = Brain()
    world = world_with(monkeypatch, brain)
    principal, cid = chat(world)
    world.runner.run_once(principal, "test")  # the Lead's turn only: the child is queued
    _, kids = children_of(world, principal)
    world.tasks.cancel(principal, kids[0].id, TaskCancel())
    drain(world, principal)
    final = agent_messages(world, principal, cid)[-1]
    assert "CANCELLED" in final and RESULT not in final
    assert not any(
        "Do job 0" in r.turns[0].text for r in brain.requests
    )  # the specialist never ran


def test_a_foreign_tenant_agent_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    brain = Brain()
    world = world_with(monkeypatch, brain)
    other = world.owner(world.orgs[1].tenant_id)
    brain.target_id = str(world.agents.list(other)[0].id)
    principal, cid = chat(world)
    drain(world, principal)
    _, kids = children_of(world, principal)
    assert kids == []  # nothing delegated, nothing consolidated
    assert agent_messages(world, principal, cid) == ["I could not delegate that."]
    assert world.tasks.list_tasks(other, limit=100) == []  # the other tenant was never touched


def test_only_lead_tiers_delegate_and_a_consolidation_cannot_delegate_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Brain()
    world = world_with(monkeypatch, brain)
    assert world.runner._delegation is not None
    world.runner._delegation = dataclasses.replace(
        world.runner._delegation, max_rounds=1
    )  # no reassessment round
    principal, _ = chat(world)
    drain(world, principal)
    offered = {r.turns[0].text[:30]: {t.name for t in r.tools} for r in brain.requests}
    assert "delegate_task" in offered["Plan a launch carousel"]
    assert offered["Do job 0"] == set()  # a nano specialist gets no delegation tools
    consolidation = next(v for k, v in offered.items() if k.startswith("Work you delegated"))
    assert "delegate_task" not in consolidation
    child = children_of(world, principal)[1][0]
    step = world.tasks.steps(principal, child.id)[0]
    assert (
        world.runner._delegate(
            principal,
            child,
            step,
            "worker",
            {"agent_id": str(child.agent_id), "title": "x", "instructions": "y"},
        )
        == "depth_limit"
    )


def test_the_number_of_children_is_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    brain = Brain()
    brain.twice = True
    world = world_with(monkeypatch, brain)
    world.runner._delegation = world._policy(max_children=1)
    principal, _ = chat(world)
    drain(world, principal)
    parent, kids = children_of(world, principal)
    assert len(kids) == 1
    out = world.tasks.steps(principal, parent.id)[0].output
    assert out is not None and out["escalation_denied"] == ["child_limit"]


# ---------------------------------------------------------------- independent / coordinated / hybrid


def test_direct_team_and_hybrid_tasks_keep_one_clear_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    brain = Brain()
    world = world_with(monkeypatch, brain)
    principal = world.owner(world.orgs[0].tenant_id)
    roster = {a.name: a for a in world.agents.list(principal)}
    policy = world._policy()
    direct = submit_task(
        world.tasks, policy, principal, "Carousel", "Draft a carousel", roster["Research Agent"].id
    )
    team = submit_task(world.tasks, policy, principal, "Launch", "Plan a launch")
    assert direct.agent_id == roster["Research Agent"].id and direct.input["intake"] == "direct"
    assert team.agent_id == roster["Lead Agent"].id and team.input["intake"] == "team"
    drain(world, principal)
    rows = {t.id: t for t in world.tasks.list_tasks(principal, limit=100)}
    assert rows[direct.id].status is TaskStatus.COMPLETED
    assert mode_of(rows[direct.id], world.tasks.steps(principal, direct.id)) == "direct"
    assert mode_of(rows[team.id], world.tasks.steps(principal, team.id)) == "coordinated"
    children = [t for t in rows.values() if t.parent_task_id == team.id]
    assert len(children) == 1 and all(t.parent_task_id != direct.id for t in rows.values())
    seen = [(r.turns[0].text, {t.name for t in r.tools}) for r in brain.requests]
    assert ("Draft a carousel", set()) in seen  # the direct task never saw delegation tools


def test_a_worker_tier_specialist_given_a_direct_task_is_not_orchestrated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Brain()
    world = world_with(monkeypatch, brain)
    principal = world.owner(world.orgs[0].tenant_id)
    senior = world.agents.create(
        principal, AgentCreate(name="Senior Analyst", instructions="Analyse.", tier="worker")
    )
    submit_task(world.tasks, world._policy(), principal, "Analyse", "Analyse sales", senior.id)
    drain(world, principal)
    assert all("delegate_task" not in {t.name for t in r.tools} for r in brain.requests)
    assert [t for t in world.tasks.list_tasks(principal, limit=100) if t.parent_task_id] == []


def test_unavailable_or_foreign_agents_cannot_be_assigned(monkeypatch: pytest.MonkeyPatch) -> None:
    world = world_with(monkeypatch, Brain())
    principal = world.owner(world.orgs[0].tenant_id)
    other = world.owner(world.orgs[1].tenant_id)
    policy = world._policy()
    foreign = world.agents.list(other)[0].id
    with pytest.raises(TenantNotFoundError):
        submit_task(world.tasks, policy, principal, "x", "y", foreign)
    off = next(a for a in world.agents.list(principal) if a.name == "Research Agent")
    world.agents.update(principal, off.id, AgentUpdate(enabled=False))
    with pytest.raises(ConflictError):
        submit_task(world.tasks, policy, principal, "x", "y", off.id)
    assert world.tasks.list_tasks(principal, limit=100) == []
    assert world.tasks.list_tasks(other, limit=100) == []


def test_a_cancelled_direct_task_never_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    brain = Brain()
    world = world_with(monkeypatch, brain)
    principal = world.owner(world.orgs[0].tenant_id)
    agent = next(a for a in world.agents.list(principal) if a.name == "Research Agent")
    task = submit_task(world.tasks, world._policy(), principal, "x", "Never run me", agent.id)
    world.tasks.cancel(principal, task.id, TaskCancel())
    drain(world, principal)
    assert (
        brain.requests == [] and world.tasks.get(principal, task.id).status is TaskStatus.CANCELLED
    )


def test_a_team_task_without_a_lead_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    world = world_with(monkeypatch, Brain())
    principal = world.owner(world.orgs[0].tenant_id)
    lead = next(a for a in world.agents.list(principal) if a.name == "Lead Agent")
    world.agents.update(principal, lead.id, AgentUpdate(enabled=False))
    with pytest.raises(IntakeError):
        submit_task(world.tasks, world._policy(), principal, "x", "y")


# ---------------------------------------------------------------- coordinator designation


def test_only_designated_coordinators_orchestrate_and_a_change_applies_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Brain()
    world = world_with(monkeypatch, brain)
    principal = world.owner(world.orgs[0].tenant_id)
    roster = {a.name: a for a in world.agents.list(principal)}
    assert roster["Lead Agent"].coordinator and not roster["Research Agent"].coordinator
    world.agents.update(principal, roster["Lead Agent"].id, AgentUpdate(coordinator=False))
    task = submit_task(
        world.tasks, world._policy(), principal, "t", "Plan it", roster["Lead Agent"].id
    )
    drain(world, principal)  # demoted: no tools, no children, even at the worker tier
    assert all(not r.tools for r in brain.requests) and task.input["intake"] == "direct"
    world.agents.update(principal, roster["Research Agent"].id, AgentUpdate(coordinator=True))
    submit_task(
        world.tasks, world._policy(), principal, "t2", "Plan again", roster["Research Agent"].id
    )
    drain(world, principal)
    last = [r for r in brain.requests if r.turns[0].text == "Plan again"][0]
    assert "delegate_task" in {
        t.name for t in last.tools
    }  # promoted: orchestrates, nano tier or not


def test_several_coordinators_are_several_teams_and_never_each_others_workers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brain = Brain()
    world = world_with(monkeypatch, brain)
    principal = world.owner(world.orgs[0].tenant_id)
    other = world.owner(world.orgs[1].tenant_id)
    policy = world._policy()
    second = world.agents.create(
        principal,
        AgentCreate(name="Ops Lead", instructions="Lead ops.", tier="worker", coordinator=True),
    )
    with pytest.raises(IntakeError) as ambiguous:
        submit_task(world.tasks, policy, principal, "x", "y")
    assert ambiguous.value.code == "ambiguous_coordinator"
    spec = next(a for a in world.agents.list(principal) if a.name == "Research Agent")
    for bad in (spec.id, world.agents.list(other)[0].id):  # a specialist, another tenant's agent
        with pytest.raises(IntakeError) as refused:
            submit_task(world.tasks, policy, principal, "x", "y", coordinator_id=bad)
        assert refused.value.code == "not_a_coordinator"
    with pytest.raises(IntakeError) as both:
        submit_task(world.tasks, policy, principal, "x", "y", spec.id, second.id)
    assert both.value.code == "agent_or_coordinator"
    team = submit_task(
        world.tasks, policy, principal, "t", "Plan a launch", coordinator_id=second.id
    )
    assert team.agent_id == second.id and team.input["intake"] == "team"
    drain(world, principal)
    lead_request = brain.requests[0]
    assert "Ops Lead (id" not in lead_request.system and "Lead Agent (id" not in lead_request.system
    assert "Research Agent (id" in lead_request.system


def test_intake_declares_the_tool_scope_and_defaults_to_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = world_with(monkeypatch, Brain())
    principal = world.owner(world.orgs[0].tenant_id)
    agent = next(a for a in world.agents.list(principal) if a.name == "Research Agent").id
    policy = world._policy()
    plain = submit_task(world.tasks, policy, principal, "a", "b", agent)
    scoped = submit_task(
        world.tasks, policy, principal, "a", "c", agent, tool_scope=["gmail.search_messages"]
    )
    assert plain.tool_scope == [] and scoped.tool_scope == ["gmail.search_messages"]
