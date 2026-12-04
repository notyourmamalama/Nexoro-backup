# ruff: noqa: E501, S101, F401, F811
"""S4-T16 on a REAL PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): a model-driven task through two
registered tools, persisted. The model is a double that decides from what it is shown; the browser engine is the
dictionary-of-pages fake; everything else (task service, runner, sandbox manager and repository, executor,
connection service, grants, tenant rules) is production code over a throwaway cluster. Nothing reaches a network,
E2B or a paid model. Disposable tenants, agents, skills, connections and tasks only."""

import json
from typing import Any
from uuid import UUID

import pytest

from app.connectors.browser import TOOLS, BrowserProvider
from app.connectors.computer import PLACEHOLDER_KEY
from app.connectors.crypto import CredentialCipher
from app.connectors.executor import ToolExecutor
from app.connectors.models import InvokeRequest
from app.connectors.provider import ToolRegistry
from app.connectors.service import ConnectionService
from app.core.security.contracts import TenantNotFoundError
from app.execution.runner import TaskRunner
from app.sandbox.models import Limits
from app.sandbox.service import SandboxManager
from app.skills.models import SkillCreate
from app.tasks.models import TaskCreate, TaskStatus
from tests.browser_agent_world import MAX_ACTIONS, MAX_TURNS, WALL_SECONDS, synthetic_site
from tests.fake_browser import FakeBrowserBackend
from tests.pg_support import Member, principal_of
from tests.test_agent_tool_selection import (
    NOTE,
    Chooser,
    Notes,
    browse_then_look_up,
    only_look_up,
)
from tests.test_browser_environment import MASTER, model_step
from tests.test_connectors import CONTRACT, K1
from tests.test_pg_integration import Stack, fresh_cluster, pg_cluster, stack  # noqa: F401

pytestmark = pytest.mark.pgreal

IDS = [t.id for t in TOOLS] + ["notes.lookup"]


class Side:
    """One disposable tenant: an owner, an agent holding a skill that needs the five browser tools and the notes
    tool, a connection for each (browser limited to docs.example.com) and a grant of both to the agent."""

    def __init__(self, w: "World") -> None:
        s = w.stack
        self.owner: Member = s.member()
        self.po = principal_of(self.owner)
        self.agent: UUID = s.agent(self.owner)
        skill = s.skills.create_skill(
            self.po,
            SkillCreate(
                name="Browse and note", instructions="Use the tools.",
                required_tools=[{"name": t} for t in IDS], input_schema=CONTRACT, output_schema=CONTRACT,
            ),
        )  # fmt: skip
        s.skills.assign(self.po, self.agent, skill.id, 1)
        self.skill = skill.id
        self.browser = w.service.connect_api_key(
            self.po,
            "browser",
            "web",
            PLACEHOLDER_KEY,
            metadata={"allowed_domains": "docs.example.com"},
        )
        self.notes = w.service.connect_api_key(self.po, "notes", "notes", PLACEHOLDER_KEY)
        for c in (self.browser, self.notes):
            w.service.grant(self.po, c.id, self.agent)
        self.w = w

    def submit(self) -> Any:
        return self.w.stack.tasks.create(
            self.po,
            TaskCreate(
                title="browse and look up", agent_id=self.agent, tool_scope=IDS, skill_id=self.skill,
                skill_version=1, max_attempts=1,
                steps=[{"title": "model", "input": model_step()}],
            ),
        )  # fmt: skip


class World:
    def __init__(self, stack: Stack, policy: Any) -> None:
        self.stack = stack
        self.notes = Notes()
        self.backend = FakeBrowserBackend(MASTER, synthetic_site())
        self.model = Chooser(policy, self.backend)
        registry = ToolRegistry([BrowserProvider(), self.notes])
        self.service = ConnectionService(
            stack.connectors, registry, CredentialCipher(K1), agents=stack.agents
        )
        self.executor = ToolExecutor(
            stack.connectors, registry, self.service, stack.agents, stack.skills, stack.tasks_repo,
            sandboxes=stack.active,
        )  # fmt: skip
        self.direct = ToolExecutor(  # outside any sandbox: a direct call, to prove the permission checks alone
            stack.connectors, registry, self.service, stack.agents, stack.skills, stack.tasks_repo
        )
        self.sandbox = SandboxManager(
            stack.sandbox_repo, self.executor, self.backend, registry=stack.active,
            environment_key=MASTER, platform_egress=("docs.example.com", "www.example.org"),
            limits=Limits(wall_seconds=WALL_SECONDS, max_steps=MAX_TURNS + 2, max_tool_calls=MAX_ACTIONS),
        )  # fmt: skip
        self.runner = TaskRunner(stack.tasks, self.executor, self.sandbox, model=self.model)
        self.a, self.b = Side(self), Side(self)

    def run(self, side: Side) -> Any:
        dispatcher = principal_of(self.stack.member(side.owner.tenant, role="member"))
        return self.runner.run_once(dispatcher, "s4t16-worker")

    def executions(self, side: Side, task: Any) -> list[tuple[str, str, str | None]]:
        rows = self.stack.read(
            side.owner,
            "SELECT tool_id, status, error_code FROM nexoro.tool_executions WHERE task_id = %s ORDER BY created_at, id",
            (task.id,),
        )
        return [(r[0], r[1], r[2]) for r in rows]


def test_a_model_driven_task_is_persisted_with_both_tools_chosen_from_observations(
    stack: Stack,
) -> None:
    w = World(stack, browse_then_look_up)
    task = w.a.submit()
    assert w.run(w.a).outcome == "completed"
    done = stack.tasks.get(w.a.po, task.id)  # read back through the tenant's own transaction
    assert done.status is TaskStatus.COMPLETED
    [step] = stack.tasks.steps(w.a.po, task.id)
    out = step.output
    assert out["text"] == NOTE and out["turns"] == 3
    assert [c["tool_id"] for c in out["tool_calls"]] == ["browser.navigate", "notes.lookup"]
    assert w.executions(w.a, task) == [
        ("browser.navigate", "succeeded", None),
        ("notes.lookup", "succeeded", None),
    ]
    assert [a["tool"] for a in w.backend.executed] == [
        "browser.navigate"
    ]  # dispatch followed the model
    assert w.notes.calls == [{"topic": "NEXORO-SYNTHETIC-INDEX-OK"}]
    assert w.backend.live() == 0 and w.backend.provisioned == 1  # one sandbox, cleaned up
    stored = json.dumps(out, default=str)
    assert PLACEHOLDER_KEY not in stored and MASTER.hex() not in stored


def test_a_second_scenario_selects_only_the_other_tool_and_the_browser_never_runs(
    stack: Stack,
) -> None:
    w = World(stack, only_look_up)
    task = w.a.submit()
    assert w.run(w.a).outcome == "completed"
    assert w.executions(w.a, task) == [("notes.lookup", "succeeded", None)]
    assert w.backend.executed == [] and w.notes.calls == [{"topic": "pricing"}]


def test_another_tenant_sees_nothing_of_the_task_and_cannot_use_its_connections(
    stack: Stack,
) -> None:
    w = World(stack, browse_then_look_up)
    task = w.a.submit()
    w.run(w.a)
    assert w.executions(w.b, task) == []  # tenant B's transaction cannot read tenant A's executions
    with pytest.raises(Exception):  # noqa: B017 - the task is simply not there for B
        stack.tasks.get(w.b.po, task.id)
    mine = w.b.submit()  # B's own agent holds no grant on A's notes connection
    with pytest.raises(TenantNotFoundError):  # a foreign connection cannot even be named
        w.direct.invoke(
            w.b.po,
            InvokeRequest(
                tool_id="notes.lookup", connection_id=w.a.notes.id, agent_id=w.b.agent,
                skill_id=w.b.skill, task_id=mine.id, input={"topic": "x"},
            ),
        )  # fmt: skip
    assert w.executions(w.b, mine) == []
    assert w.notes.calls == [
        {"topic": "NEXORO-SYNTHETIC-INDEX-OK"}
    ]  # only tenant A's own call ever ran
