# ruff: noqa: E501, S101, F401, F811, S608
"""S4-T16 on a REAL PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): the Lead -> browser specialist path, persisted.
Natural-language goal -> intake to the Lead -> the Lead's model delegates to the specialist it picks from its roster ->
the specialist's model calls registered tools -> the worker dispatches them through the real executor and sandbox
manager -> observations return -> the Lead's consolidation holds the specialist's actual result. Two tenants run the
same path side by side. Real: task service and repositories, delegation, runner, sandbox repository and manager,
executor, connection service, grants. Doubles: the model and the page engine. No network, E2B or paid model."""

from typing import Any
from uuid import UUID

import pytest

from app.agents.models import AgentCreate, AgentUpdate
from app.agents.service import AgentService
from app.core.security.contracts import TenantNotFoundError
from app.execution.intake import submit_task
from app.execution.runner import TaskRunner
from tests.browser_agent_world import GOAL, HIDDEN, INDEX, ReactiveModel
from tests.pg_support import principal_of, rows, scalar
from tests.test_delegated_browser import POLICY, SCOPE, Team
from tests.test_pg_agent_tools import IDS, Side, World
from tests.test_pg_integration import Stack, fresh_cluster, pg_cluster, stack  # noqa: F401

pytestmark = pytest.mark.pgreal


class Hier(World):
    """The World's two tenants, each with a browser specialist; now each also has a Lead and a tool-less decoy."""

    def __init__(self, stack: Stack, specialist: Any) -> None:
        super().__init__(
            stack, specialist
        )  # builds the registry, executor, sandbox manager and both tenants
        self.team = Team(specialist)
        self.runner = TaskRunner(
            stack.tasks, self.executor, self.sandbox, model=self.team, delegation=POLICY
        )
        agents = AgentService(stack.agents)
        for side in (self.a, self.b):
            agents.update(side.po, side.agent, AgentUpdate(name="Web Researcher"))
            side.lead = agents.create(
                side.po, AgentCreate(name="Lead", instructions="lead", coordinator=True)
            ).id
            side.decoy = agents.create(
                side.po, AgentCreate(name="Archivist", instructions="archive")
            ).id

    def goal(self, side: Side) -> UUID:
        return submit_task(
            self.stack.tasks, POLICY, side.po, "Look something up", GOAL, tool_scope=SCOPE
        ).id

    def drain(self, side: Side) -> None:
        dispatcher = principal_of(self.stack.member(side.owner.tenant, role="member"))
        for _ in range(30):
            if self.runner.run_once(dispatcher, "s4t16-lead-worker").outcome == "idle":
                return

    def tasks_of(self, side: Side) -> list[tuple[Any, ...]]:
        return rows(
            self.stack.cluster,
            "SELECT id, parent_task_id, agent_id, status, origin, delegated_by_agent_id, input FROM nexoro.tasks WHERE tenant_id = %s ORDER BY created_at, id",
            [side.owner.tenant],
        )

    def out(self, task_id: UUID) -> dict[str, Any]:
        out = scalar(
            self.stack.cluster,
            "SELECT output FROM nexoro.task_steps WHERE task_id = %s ORDER BY step_order LIMIT 1",
            [task_id],
        )
        assert isinstance(out, dict)
        return out


def test_the_lead_to_browser_specialist_path_is_persisted_per_tenant(stack: Stack) -> None:
    w = Hier(stack, ReactiveModel().complete)
    goals = {w.a: w.goal(w.a), w.b: w.goal(w.b)}
    for side in (w.a, w.b):
        w.drain(side)
    for side, goal_id in goals.items():
        tasks = w.tasks_of(side)
        goal = next(t for t in tasks if t[0] == goal_id)
        assert (
            goal[2] == side.lead and goal[3] == "completed" and goal[6]["intake"] == "team"
        )  # entered through the Lead
        [child] = [
            t for t in tasks if t[1] == goal_id
        ]  # exactly one delegation, to the browser specialist
        assert (child[2], child[3], child[4], child[5]) == (
            side.agent,
            "completed",
            "delegation",
            side.lead,
        )
        synth = next(t for t in tasks if t[6].get("synthesis_of") == str(goal_id))
        assert synth[2] == side.lead and synth[3] == "completed"
        assert side.decoy not in {t[2] for t in tasks}  # the Archivist was never chosen
        # the delegation is recorded on the Lead's step; the specialist's answer is the page's second-page fact
        assert [d["child_task_id"] for d in w.out(goal_id)["delegation"]["children"]] == [
            str(child[0])
        ]
        assert w.out(child[0])["text"] == HIDDEN
        assert [c["tool_id"] for c in w.out(child[0])["tool_calls"]] == [
            "browser.navigate",
            "browser.click",
        ]
        # the Lead's final reply is built from the specialist's actual result
        final = w.out(synth[0])["text"]
        assert final.startswith("CONSOLIDATED") and HIDDEN in final
        # persisted executions: both attributed to the specialist's child task; nothing else ran in this tenant
        ex = rows(
            stack.cluster,
            "SELECT tool_id, status, task_id, agent_id FROM nexoro.tool_executions WHERE tenant_id = %s ORDER BY created_at, id",
            [side.owner.tenant],
        )
        assert [(r[0], r[1], r[2], r[3]) for r in ex] == [
            ("browser.navigate", "succeeded", child[0], side.agent),
            ("browser.click", "succeeded", child[0], side.agent),
        ]
        # one sandbox execution per task (Lead, specialist, consolidation), all completed and cleaned up
        assert (
            scalar(
                stack.cluster,
                "SELECT count(*) FROM nexoro.sandbox_executions WHERE tenant_id = %s AND status = 'completed'",
                [side.owner.tenant],
            )
            == 3
        )
    # the observations returned to the specialist in each tenant's run: the landing page, then the second page
    spec = [r for r in w.team.requests if any(t.name == "browser_navigate" for t in r.tools)]
    assert len(spec) == 6 and all(INDEX in r.turns[-1].text for r in spec[1::3])
    assert w.backend.live() == 0
    # isolation across the path: no parent link crosses tenants, and B cannot see A's tasks, steps or executions
    assert (
        scalar(
            stack.cluster,
            "SELECT count(*) FROM nexoro.tasks k JOIN nexoro.tasks p ON p.id = k.parent_task_id WHERE k.tenant_id <> p.tenant_id",
        )
        == 0
    )
    a_ids = [t[0] for t in w.tasks_of(w.a)]
    assert len(a_ids) == 3 and not set(a_ids) & {t[0] for t in w.tasks_of(w.b)}
    with pytest.raises(Exception):  # noqa: B017 - not there for tenant B
        stack.tasks.get(w.b.po, a_ids[0])
    assert (
        scalar(
            stack.cluster,
            "SELECT count(*) FROM nexoro.tool_executions WHERE tenant_id = %s AND task_id = ANY(%s)",
            [w.b.owner.tenant, a_ids],
        )
        == 0
    )
