# ruff: noqa: E501
"""S4-T16, offline: a natural-language goal enters through the LEAD, the Lead picks the browser specialist from its
roster, the specialist's model calls registered tools through the real tool interface, and the answer returns through the
Lead's consolidation. Real: intake, task service, delegation, runner, sandbox manager, executor, browser driver.
Doubles: the model (one double playing Lead, specialist and consolidation by what each request shows) and the page
engine. In-memory repositories (PostgreSQL: ``test_pg_delegated_browser.py``). No network, E2B or paid model."""

import re
from collections.abc import Callable

from app.agents.models import AgentCreate, AgentUpdate
from app.agents.service import AgentService
from app.execution.delegation import DelegationPolicy
from app.execution.intake import submit_task
from app.execution.runner import TaskRunner
from app.llm.contracts import ModelRequest, ModelResponse
from app.tasks.models import Task, TaskStatus
from tests.browser_agent_world import (
    GOAL,
    HIDDEN,
    INDEX,
    ReactiveModel,
    call,
    response,
    synthetic_site,
)
from tests.fake_browser import FakeBrowserBackend
from tests.test_agent_tool_selection import Notes, only_look_up
from tests.test_browser_environment import IDS, MASTER, Rig
from tests.test_connectors import OWNER

POLICY = DelegationPolicy(tier_aliases={"nano": "m", "worker": "m", "boss": "m"})
SCOPE = [*IDS, "notes.lookup"]


class Team:
    """The Lead's model decides from what its request shows: it reads the roster in its system prompt and delegates to
    the specialist whose listed tools are the browser's. The specialist's choices come from ``specialist``."""

    name = "team"

    def __init__(self, specialist: Callable[[ModelRequest], ModelResponse]) -> None:
        self.specialist, self.requests = specialist, []  # type: ignore[var-annotated]

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        first, names = request.turns[0].text, {t.name for t in request.tools}
        if first.startswith("Work you delegated has finished"):
            return response(text="CONSOLIDATED\n" + first)
        if "delegate_task" in names:  # the Lead
            if len(request.turns) > 1:
                return response(text="could not delegate")
            roster = [
                ln
                for ln in request.system.splitlines()
                if "(id " in ln and "browser.navigate" in ln
            ]
            assert len(roster) == 1, request.system  # exactly one specialist offers the browser
            agent_id = re.search(r"\(id ([0-9a-f-]{36})", roster[0])
            assert agent_id is not None
            return call(
                "delegate_task",
                {"agent_id": agent_id.group(1), "title": "Browse", "instructions": first[:3500]},
                "d1",
            )
        return self.specialist(request)


class Hier:
    def __init__(self, specialist: Callable[[ModelRequest], ModelResponse]) -> None:
        self.backend = FakeBrowserBackend(MASTER, synthetic_site())
        self.notes = Notes()
        self.rig = Rig(self.backend, extra=(self.notes,))
        self.model = Team(specialist)
        agents = AgentService(self.rig.env.agents)
        self.browser = self.rig.agent  # holds the browser skill and both grants
        agents.update(OWNER, self.browser, AgentUpdate(name="Web Researcher"))
        self.decoy = agents.create(
            OWNER, AgentCreate(name="Archivist", instructions="archive")
        ).id  # no tools at all
        self.lead = agents.create(
            OWNER, AgentCreate(name="Lead", instructions="lead", coordinator=True)
        ).id
        self.runner = TaskRunner(
            self.rig.tasks, self.rig.executor, self.rig.sandbox, model=self.model, delegation=POLICY
        )

    def submit(self) -> Task:
        return submit_task(
            self.rig.tasks, POLICY, OWNER, "Look something up", GOAL, tool_scope=SCOPE
        )

    def drain(self) -> None:
        for _ in range(40):
            if self.runner.run_once(OWNER, "w").outcome == "idle":
                return

    def tasks(self) -> list[Task]:
        return self.rig.tasks.list_tasks(OWNER, limit=100)

    def child(self) -> Task:
        return next(t for t in self.tasks() if "delegation" in t.input)

    def final(self) -> str:
        synth = next(t for t in self.tasks() if "synthesis_of" in t.input)
        out = self.rig.tasks.steps(OWNER, synth.id)[0].output
        assert out is not None
        return str(out["text"])


def test_a_goal_to_the_lead_is_delegated_to_the_browser_specialist_which_browses_and_the_lead_reports() -> (
    None
):
    model_ref = ReactiveModel()
    h = Hier(model_ref.complete)
    goal = h.submit()
    assert (
        goal.agent_id == h.lead and goal.input["intake"] == "team"
    )  # 1: entered through the Lead, in words
    h.drain()
    lead_request = h.model.requests[0]
    assert "delegate_task" in {t.name for t in lead_request.tools}
    assert not any(
        t.name.startswith("browser_") for t in lead_request.tools
    )  # the Lead itself holds no browser tool
    assert (
        "Web Researcher (id" in lead_request.system and "Archivist (id" in lead_request.system
    )  # 2: a real choice
    child = h.child()  # 3: the specialist received the delegated task
    assert (child.parent_task_id, child.agent_id, child.status) == (
        goal.id,
        h.browser,
        TaskStatus.COMPLETED,
    )
    assert child.origin.value == "delegation" and child.delegated_by_agent_id == h.lead
    assert GOAL[:60] in str(
        h.rig.tasks.steps(OWNER, child.id)[0].input
    )  # the goal's words reached the specialist
    # 4: the specialist's model was offered the registered tools and chose them through the tool interface
    specialist_first = next(
        r for r in h.model.requests if any(t.name == "browser_navigate" for t in r.tools)
    )
    assert {t.name for t in specialist_first.tools} >= {
        "browser_navigate",
        "browser_click",
        "notes_lookup",
    }
    # 5: the worker dispatched the selected tools, attributed to the child task and the specialist
    runs = [(e.tool_id, e.status.value, e.task_id, e.agent_id) for e in h.rig.env.repo._executions]
    assert runs == [
        ("browser.navigate", "succeeded", child.id, h.browser),
        ("browser.click", "succeeded", child.id, h.browser),
    ]
    assert [a["tool"] for a in h.backend.executed] == ["browser.navigate", "browser.click"]
    # 6 + 7: the observation returned to the specialist; its answer is the fact that only the second page held
    spec_requests = [
        r for r in h.model.requests if any(t.name == "browser_navigate" for t in r.tools)
    ]
    assert INDEX in str(spec_requests[1].turns[-1].text) and HIDDEN in str(
        spec_requests[2].turns[-1].text
    )
    assert h.rig.tasks.steps(OWNER, child.id)[0].output["text"] == HIDDEN
    # 8: the final result returns through the Lead's consolidation, built from the child's ACTUAL result
    assert HIDDEN in h.final() and h.final().startswith("CONSOLIDATED")
    assert h.notes.calls == [] and h.decoy not in {
        t.agent_id for t in h.tasks()
    }  # nothing else ran
    assert h.backend.live() == 0  # every sandbox (Lead, specialist, consolidation) was cleaned up


def test_the_delegated_specialist_can_equally_choose_the_other_registered_tool() -> None:
    h = Hier(only_look_up)
    h.submit()
    h.drain()
    child = h.child()
    assert child.status is TaskStatus.COMPLETED
    assert [(e.tool_id, e.task_id) for e in h.rig.env.repo._executions] == [
        ("notes.lookup", child.id)
    ]
    assert h.backend.executed == [] and h.notes.calls == [
        {"topic": "pricing"}
    ]  # delegation did not force the browser
    assert h.rig.tasks.steps(OWNER, child.id)[0].output["text"] == "done"


def test_a_goal_with_no_tool_scope_gives_no_tool_to_anyone_in_the_hierarchy() -> None:
    h = Hier(ReactiveModel().complete)
    submit_task(h.rig.tasks, POLICY, OWNER, "No tools", GOAL, tool_scope=[])
    h.drain()
    assert (
        h.backend.executed == [] and h.rig.env.repo._executions == []
    )  # no scope on the goal: no tool anywhere
