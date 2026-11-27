# ruff: noqa: E501
"""Connector tools inside the coordinator hierarchy (offline): a Lead delegates, the specialist's
model calls a REAL tool through the executor (Gmail over a mocked Google), and the Lead consolidates.
Real task engine, delegation, executor, sandbox and credential store; only the model is scripted."""

import re
from typing import Any

import pytest
from httpx import Response

from app.agents.models import AgentCreate, AgentUpdate
from app.agents.service import AgentService
from app.connectors import gmail
from app.execution.delegation import DelegationPolicy
from app.execution.runner import TaskRunner
from app.llm.contracts import ModelRequest, ModelResponse, ToolUse, Usage
from app.tasks.models import Task, TaskCreate, TaskStatus
from tests.test_connectors import OWNER, OWNER_B
from tests.test_task_runner import SEARCH, Rig

WIRE = "gmail_search_messages"
FOUND = "1 unread message: m1"


def reply(text: str = "", uses: tuple[ToolUse, ...] = ()) -> ModelResponse:
    return ModelResponse(
        text=text,
        tool_uses=uses,
        stop_reason="tool_use" if uses else "end_turn",
        usage=Usage(input_tokens=5, output_tokens=5),
        model="m",
    )


class Brain:
    """The Lead delegates to ``target`` with ``tools``; a specialist uses a tool it is offered and
    reports what the tool returned; the consolidation echoes what it was given."""

    name = "brain"

    def __init__(self) -> None:
        self.target = "Mailer"
        self.tools: list[str] | None = None
        self.requests: list[ModelRequest] = []

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        prompt, names = request.turns[0].text, {t.name for t in request.tools}
        if prompt.startswith("Work you delegated has finished"):
            return reply("CONSOLIDATED\n" + prompt)
        if "delegate_task" in names:
            if len(request.turns) > 1:
                return reply("could not delegate")
            found = re.search(rf"{self.target} \(id ([0-9a-f-]{{36}})", request.system)
            args: dict[str, Any] = {
                "agent_id": found.group(1) if found else "",
                "title": "Check mail",
                "instructions": "Look for unread mail",
            }
            if self.tools is not None:
                args["tools"] = self.tools
            return reply("delegating", (ToolUse(id="d", name="delegate_task", input=args),))
        if WIRE in names and len(request.turns) == 1:
            return reply("", (ToolUse(id="t", name=WIRE, input={"query": "is:unread"}),))
        if len(request.turns) > 1:  # the tool result is in: report it
            return reply("Mail check: " + FOUND)
        return reply("I have no mail tool")


class Hier:
    def __init__(self) -> None:
        self.rig = Rig()
        self.brain = Brain()
        e = self.rig.env
        self.agents = AgentService(e.agents)
        self.lead = self.agents.create(
            OWNER, AgentCreate(name="Lead", instructions="lead", coordinator=True)
        ).id
        self.mailer = self.rig.agent  # holds the Gmail grant and the skill (see Rig)
        self.agents.update(OWNER, self.mailer, AgentUpdate(name="Mailer"))
        self.runner = TaskRunner(
            self.rig.tasks,
            self.rig.executor,
            self.rig.sandbox,
            model=self.brain,
            delegation=DelegationPolicy(tier_aliases={"nano": "m", "worker": "m", "boss": "m"}),
        )

    def goal(self, scope: list[str] | None = None) -> Task:
        return self.rig.tasks.create(
            OWNER,
            TaskCreate(
                title="Inbox",
                agent_id=self.lead,
                tool_scope=[SEARCH] if scope is None else scope,
                steps=[
                    {"title": "plan", "input": {"model": {"model": "m", "prompt": "Check my mail"}}}
                ],
            ),
        )

    def drain(self) -> None:
        for _ in range(40):
            if self.runner.run_once(OWNER, "w").outcome == "idle":
                if not any(t.status is TaskStatus.RETRYING for t in self.tasks()):
                    return
                self.rig.env.clock.advance(seconds=600)  # let a retry backoff pass

    def tasks(self) -> list[Task]:
        return self.rig.tasks.list_tasks(OWNER, limit=100)

    def child(self) -> Task:
        return next(t for t in self.tasks() if "delegation" in t.input)

    def final(self) -> str:
        synth = next(t for t in self.tasks() if "synthesis_of" in t.input)
        out = self.rig.tasks.steps(OWNER, synth.id)[0].output
        assert out is not None
        return str(out["text"])


@pytest.fixture
def h() -> Hier:
    return Hier()


def test_the_lead_delegates_a_real_tool_job_and_consolidates_the_tools_actual_result(
    h: Hier,
) -> None:
    goal = h.goal()
    h.drain()
    lead_system = h.brain.requests[0].system
    assert "Mailer (id" in lead_system and "Tools: gmail.search_messages" in lead_system
    child = h.child()
    assert child.parent_task_id == goal.id and child.status is TaskStatus.COMPLETED
    assert child.agent_id == h.mailer and child.tool_scope == [SEARCH]
    runs = [(e.tool_id, e.status.value, e.task_id, e.agent_id) for e in h.rig.env.repo._executions]
    assert runs == [(SEARCH, "succeeded", child.id, h.mailer)]  # attributed to the child
    assert len(h.rig.env.gmail_calls()) == 1
    assert FOUND in h.final()
    assert WIRE not in {t.name for t in h.brain.requests[0].tools}  # the Lead holds no grant


def test_a_lead_can_narrow_a_childs_tools_but_never_widen_them(h: Hier) -> None:
    h.brain.tools = ["gmail.get_message"]  # not in the Lead's own scope
    h.goal()
    h.drain()
    assert [t for t in h.tasks() if t.parent_task_id] == [] and h.rig.env.repo._executions == []
    out = h.rig.tasks.steps(OWNER, h.tasks()[0].id)[0].output
    assert out is not None and out["escalation_denied"] == ["tool_out_of_scope"]


def test_a_child_with_no_tools_cannot_use_the_connector(h: Hier) -> None:
    h.brain.tools = []
    h.goal()
    h.drain()
    assert h.child().tool_scope == [] and h.rig.env.repo._executions == []
    assert h.rig.env.gmail_calls() == [] and "I have no mail tool" in h.final()


def test_a_specialist_without_the_grant_is_not_listed_with_the_tool_nor_able_to_use_it(
    h: Hier,
) -> None:
    e = h.rig.env
    other = h.agents.create(OWNER, AgentCreate(name="Nogrant", instructions="x")).id
    e.skill(other, [SEARCH])  # the skill names the tool, but there is NO grant on the connection
    h.brain.target = "Nogrant"
    h.goal()
    h.drain()
    line = next(x for x in h.brain.requests[0].system.splitlines() if x.startswith("- Nogrant"))
    assert "Tools:" not in line
    assert e.repo._executions == [] and e.gmail_calls() == []


def test_a_provider_failure_fails_the_child_and_the_lead_never_invents_a_result(h: Hier) -> None:
    h.rig.env.google.responses[f"{gmail.API}/messages"] = Response(503, text="SENSITIVE-BODY")
    h.goal()
    h.drain()
    assert h.child().status is TaskStatus.FAILED
    final = h.final()
    assert "FAILED" in final and FOUND not in final and "SENSITIVE-BODY" not in final
    assert all(e.status.value != "succeeded" for e in h.rig.env.repo._executions)


def test_no_tool_scope_on_the_goal_means_no_tools_anywhere_in_the_hierarchy(h: Hier) -> None:
    h.goal(scope=[])
    h.drain()
    assert h.rig.env.repo._executions == [] and h.rig.env.gmail_calls() == []
    assert "Tools:" not in h.brain.requests[0].system


def test_another_tenants_worker_sees_none_of_the_hierarchy(h: Hier) -> None:
    h.goal()
    assert h.runner.run_once(OWNER_B, "wb").outcome == "idle"
    assert h.rig.env.repo._executions == [] and h.rig.env.gmail_calls() == []
