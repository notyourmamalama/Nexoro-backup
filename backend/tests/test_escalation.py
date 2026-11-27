# ruff: noqa: E501
"""Nano and tier-based escalation, through the REAL runner, sandbox, executor, task service (child
delegation) and usage accounting over the in-memory stores. Only the model providers are scripted."""

from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest
from pydantic import SecretStr

from app.agents.models import AgentCreate, AgentVersionCreate
from app.agents.service import AgentService
from app.execution.escalation import ESCALATION_TOOL, EscalationPolicy
from app.execution.runner import RunReport, TaskRunner
from app.llm.contracts import ModelError, ModelProvider, ModelResponse, Tier, ToolUse, Usage
from app.llm.fake import ScriptedProvider
from app.llm.gateway import EnvKeyStore, ModelGateway, Route
from app.tasks.models import Origin, TaskCreate, TaskStatus
from app.usage.repository import InMemoryRepository as InMemoryUsage
from app.usage.service import UsageService
from tests.test_connectors import OWNER, OWNER_B
from tests.test_task_runner import SEARCH, Rig

ALIASES: dict[Tier, str] = {"nano": "nano", "worker": "worker", "boss": "boss"}


def say(text: str = "done", i: int = 10, o: int = 5) -> ModelResponse:
    return ModelResponse(
        text=text, stop_reason="end_turn", usage=Usage(input_tokens=i, output_tokens=o), model="m"
    )


def escalate(
    reason: str = "needs reasoning",
    objective: str = "analyse the contract",
    i: int = 10,
    o: int = 5,
) -> ModelResponse:
    use = ToolUse(id="esc1", name=ESCALATION_TOOL, input={"reason": reason, "objective": objective})
    return ModelResponse(
        text="",
        tool_uses=(use,),
        stop_reason="tool_use",
        usage=Usage(input_tokens=i, output_tokens=o),
        model="m",
    )


def step(alias: str, **kw: Any) -> dict[str, Any]:
    return {"model": {"model": alias, "prompt": "do the work", **kw}}


class World:
    def __init__(
        self,
        nano: list[Any],
        worker: list[Any] | None = None,
        boss: list[Any] | None = None,
        **policy: Any,
    ) -> None:
        self.rig = Rig()
        e = self.rig.env
        svc = AgentService(e.agents)
        self.nano_agent = svc.create(
            OWNER, AgentCreate(name="nano", instructions="You are Nano.", tier="nano")
        ).id
        self.worker_agent = svc.create(
            OWNER, AgentCreate(name="worker", instructions="You are a worker.", tier="worker")
        ).id
        self.boss_agent = svc.create(
            OWNER, AgentCreate(name="boss", instructions="You are the boss.", tier="boss")
        ).id
        self.providers = {
            "p-nano": ScriptedProvider(*nano),
            "p-worker": ScriptedProvider(*(worker or [])),
            "p-boss": ScriptedProvider(*(boss or [])),
        }
        routes = {
            "nano": [Route("p-nano", "n-1", "nano")],
            "worker": [Route("p-worker", "w-1", "worker")],
            "boss": [Route("p-boss", "b-1", "boss")],
        }
        keys = EnvKeyStore({p: p for p in self.providers}, {p: "k" for p in self.providers})
        self.gateway = ModelGateway(
            routes, keys, {p: self._factory(p) for p in self.providers},
            lambda tenant: set(ALIASES) if tenant == OWNER.tenant.tenant_id else None,
        )  # fmt: skip
        self.targets: dict[str, UUID | None] = {
            "worker": self.worker_agent,
            "boss": self.boss_agent,
        }
        self.policy = EscalationPolicy(
            lambda principal, tier: self.targets.get(tier), ALIASES, **policy
        )
        self.repo = InMemoryUsage(e.clock.now, claim_check=self._holds)
        self.usage = UsageService(self.repo, e.task_repo)
        self.runner = TaskRunner(
            self.rig.tasks,
            self.rig.executor,
            self.rig.sandbox,
            usage=self.usage,
            model=self.gateway,
            escalation=self.policy,
        )

    def _factory(self, name: str) -> Callable[[SecretStr], ModelProvider]:
        return lambda key: self.providers[name]

    def _holds(self, principal: Any, fence: Any) -> bool:
        task = self.rig.env.task_repo.get_task(principal, fence.task_id)
        return bool(
            task
            and task.status is TaskStatus.RUNNING
            and task.claimed_by == fence.worker
            and task.attempts == fence.attempt
        )

    def task(self, agent: UUID, alias: str, scope: list[str] | None = None, **kw: Any) -> Any:
        body = TaskCreate(
            title="contract",
            agent_id=agent,
            tool_scope=scope or [],
            steps=[{"title": "s", "input": step(alias, **kw)}],
        )
        return self.rig.tasks.create(OWNER, body)

    def run(self, principal: Any = OWNER) -> RunReport:
        return self.runner.run_once(principal, "w1")

    def out(self, task_id: UUID) -> dict[str, Any]:
        output = self.rig.tasks.steps(OWNER, task_id)[0].output
        assert output is not None
        return output

    def tokens(self, task_id: UUID) -> list[tuple[str, str | None]]:
        return sorted(
            (r.category.value, r.provider)
            for r in self.repo._records
            if r.task_id == task_id and r.category.value.startswith("model_")
        )


def children(w: World, parent: UUID) -> list[Any]:
    return w.rig.tasks.list_tasks(OWNER, parent_task_id=parent)


def test_nano_runs_a_task_by_itself_through_the_gateway_at_its_own_tier() -> None:
    w = World(nano=[say("hello")])
    task = w.task(w.nano_agent, "nano")
    assert w.run().outcome == "completed"
    out = w.out(task.id)
    assert (out["text"], out["provider"], "escalation" not in out) == ("hello", "p-nano", True)
    sent = w.providers["p-nano"].requests[0]
    assert (sent.model, sent.max_tier, sent.tenant_id) == (
        "n-1",
        "nano",
        OWNER.tenant.tenant_id,
    )  # alias rewritten by the gateway
    assert ESCALATION_TOOL in [t.name for t in sent.tools]  # offered to nano only
    assert children(w, task.id) == []
    assert w.tokens(task.id) == [
        ("model_input_tokens", "p-nano"),
        ("model_output_tokens", "p-nano"),
    ]


def test_a_worker_is_not_offered_escalation_and_cannot_ask_for_it() -> None:
    w = World(nano=[], worker=[escalate(), say("handled")])
    task = w.task(w.worker_agent, "worker")
    assert w.run().outcome == "completed"
    assert ESCALATION_TOOL not in [t.name for t in w.providers["p-worker"].requests[0].tools]
    assert (
        w.providers["p-worker"].requests[1].turns[-1].is_error
    )  # "unknown tool": it was never available
    assert children(w, task.id) == []


def test_escalation_hands_the_task_to_a_stronger_worker_as_a_recorded_child_task() -> None:
    w = World(
        nano=[escalate("needs reasoning", "analyse the contract")],
        worker=[say("analysis done", 30, 12)],
    )
    parent = w.task(w.nano_agent, "nano", scope=[SEARCH])
    assert w.run().outcome == "completed"
    esc = w.out(parent.id)["escalation"]
    [child] = children(w, parent.id)
    assert (
        esc["status"],
        esc["child_task_id"],
        esc["from_tier"],
        esc["to_tier"],
        esc["reason"],
    ) == ("escalated", str(child.id), "nano", "worker", "needs reasoning")
    assert (
        child.parent_task_id,
        child.origin,
        child.agent_id,
        child.depth,
        child.delegated_by_agent_id,
    ) == (parent.id, Origin.DELEGATION, w.worker_agent, 1, w.nano_agent)
    assert (
        child.tool_scope == [SEARCH]
        and child.input["escalation"]["from_task_id"] == str(parent.id)
        and child.input["escalation"]["to_tier"] == "worker"
    )
    assert w.rig.tasks.get(OWNER, parent.id).status is TaskStatus.COMPLETED
    # the child runs through the same runner, at the worker tier, served by the worker's provider
    assert w.run().outcome == "completed"
    done = w.out(child.id)
    assert (done["text"], done["provider"]) == ("analysis done", "p-worker")
    assert (
        w.providers["p-worker"].requests[0].max_tier == "worker"
        and w.providers["p-worker"].requests[0].model == "w-1"
    )
    assert w.tokens(child.id) == [
        ("model_input_tokens", "p-worker"),
        ("model_output_tokens", "p-worker"),
    ]
    assert w.tokens(parent.id) == [
        ("model_input_tokens", "p-nano"),
        ("model_output_tokens", "p-nano"),
    ]
    assert w.run().outcome == "idle"  # no loop: nothing else was created


@pytest.mark.parametrize(
    ("setup", "code"),
    [
        ("no_target", "no_higher_tier"),
        ("not_stronger", "target_not_stronger"),
        ("other_tenant", "target_unavailable"),
        ("bad_args", "invalid_request"),
    ],
)
def test_a_denied_escalation_leaves_no_child_and_nano_carries_on(setup: str, code: str) -> None:
    w = World(nano=[escalate(), say("i will manage")])
    if setup == "no_target":
        w.targets = {}
    elif setup == "not_stronger":
        w.targets["worker"] = w.nano_agent  # a configuration that would loop back to the same tier
    elif setup == "other_tenant":
        w.targets["worker"] = (
            AgentService(w.rig.env.agents)
            .create(OWNER_B, AgentCreate(name="x", instructions="y", tier="boss"))
            .id
        )
    else:
        w.providers["p-nano"] = ScriptedProvider(
            ModelResponse(
                text="",
                tool_uses=(ToolUse(id="e", name=ESCALATION_TOOL, input={"reason": "r"}),),
                stop_reason="tool_use",
                usage=Usage(input_tokens=1, output_tokens=1),
                model="m",
            ),
            say("fine"),
        )
    task = w.task(w.nano_agent, "nano")
    assert w.run().outcome == "completed"
    out = w.out(task.id)
    assert (
        out["escalation_denied"] == [code]
        and "escalation" not in out
        and children(w, task.id) == []
    )


def test_the_depth_limit_is_enforced_in_backend_policy() -> None:
    w = World(
        nano=[escalate()],
        worker=[escalate("still hard"), say("worker answers")],
        escalating_tiers=frozenset({"nano", "worker"}),
        max_depth=1,
    )
    parent = w.task(w.nano_agent, "nano")
    w.run()
    [child] = children(w, parent.id)
    assert w.run().outcome == "completed"  # the worker (depth 1) asked to go deeper and was refused
    assert w.out(child.id)["escalation_denied"] == ["depth_limit"] and children(w, child.id) == []


def test_a_chain_can_go_nano_to_worker_to_boss_within_the_limits_and_never_back() -> None:
    w = World(
        nano=[escalate()],
        worker=[escalate("harder")],
        boss=[say("boss answers")],
        escalating_tiers=frozenset({"nano", "worker"}),
        max_depth=2,
    )
    parent = w.task(w.nano_agent, "nano")
    w.run()
    [mid] = children(w, parent.id)
    w.run()
    [top] = children(w, mid.id)
    assert (mid.depth, top.depth, top.agent_id) == (1, 2, w.boss_agent)
    assert w.run().outcome == "completed" and w.out(top.id)["provider"] == "p-boss"
    assert (
        w.providers["p-boss"].requests[0].tools == ()
    )  # the boss has nothing to escalate to and is offered nothing


def test_an_exhausted_token_budget_refuses_escalation_and_stops_further_model_calls() -> None:
    w = World(nano=[escalate(i=30, o=30), say("never reached")], token_budget=50)
    task = w.task(w.nano_agent, "nano")
    report = w.run()
    assert (report.outcome, report.error_code) == ("failed", "token_budget_exhausted")
    assert (
        children(w, task.id) == [] and len(w.providers["p-nano"].requests) == 1
    )  # no second model call was made


def test_the_budget_follows_the_chain_so_a_child_inherits_what_its_parent_spent() -> None:
    odd = ModelResponse(
        text="",
        tool_uses=(ToolUse(id="t", name="nothing", input={}),),
        stop_reason="tool_use",
        usage=Usage(input_tokens=10, output_tokens=10),
        model="m",
    )
    w = World(nano=[escalate(i=60, o=30)], worker=[odd, say("unreachable")], token_budget=100)
    parent = w.task(w.nano_agent, "nano")
    assert (
        w.run().outcome == "completed"
    )  # 90 spent, under the 100 budget: the escalation was allowed
    [child] = children(w, parent.id)
    report = w.run()  # alone the child spent only 20, but 110 across the chain
    assert (report.error_code, len(w.providers["p-worker"].requests)) == (
        "token_budget_exhausted",
        1,
    )
    assert w.rig.tasks.get(OWNER, child.id).status is TaskStatus.FAILED


def test_child_retries_follow_the_policys_attempt_limit() -> None:
    w = World(
        nano=[escalate()],
        worker=[ModelError("rate_limited", True), say("second try")],
        max_child_attempts=2,
    )
    parent = w.task(w.nano_agent, "nano")
    w.run()
    [child] = children(w, parent.id)
    assert child.max_attempts == 2
    assert w.run().outcome == "retrying"
    w.rig.env.clock.advance(seconds=60)
    assert w.run().outcome == "completed" and w.rig.tasks.get(OWNER, child.id).attempts == 2
    once = World(
        nano=[escalate()],
        worker=[ModelError("rate_limited", True), say("unused")],
        max_child_attempts=1,
    )
    p2 = once.task(once.nano_agent, "nano")
    once.run()
    [c2] = children(once, p2.id)
    assert (
        once.run().outcome == "failed"
        and once.rig.tasks.get(OWNER, c2.id).status is TaskStatus.FAILED
    )


def test_asking_twice_for_the_same_task_reuses_the_child_instead_of_creating_another() -> None:
    w = World(nano=[escalate()], worker=[say("ok")])
    parent = w.task(w.nano_agent, "nano")
    w.run()
    [child] = children(w, parent.id)
    stored = w.rig.tasks.get(OWNER, parent.id)
    again = w.runner._escalate(
        OWNER,
        stored,
        w.rig.tasks.steps(OWNER, parent.id)[0],
        "nano",
        {"reason": "retry", "objective": "same"},
    )
    assert (
        isinstance(again, dict)
        and again["child_task_id"] == str(child.id)
        and len(children(w, parent.id)) == 1
    )


def test_a_weaker_agent_cannot_use_a_stronger_tier_directly_or_cross_tenants() -> None:
    w = World(nano=[say("x")], boss=[say("boss")])
    direct = w.task(w.nano_agent, "boss")  # a nano agent naming the boss alias
    report = w.run()
    assert (report.outcome, report.error_code) == ("failed", "model_tier_not_allowed")
    assert (
        w.providers["p-boss"].requests == []
        and w.rig.tasks.get(OWNER, direct.id).status is TaskStatus.FAILED
    )
    # tenant B has no gateway allowance at all
    other = World(nano=[say("x")])
    body = TaskCreate(
        title="b",
        agent_id=AgentService(other.rig.env.agents)
        .create(OWNER_B, AgentCreate(name="n", instructions="i", tier="nano"))
        .id,
        steps=[{"title": "s", "input": step("nano")}],
    )
    other.rig.tasks.create(OWNER_B, body)
    assert other.runner.run_once(OWNER_B, "wb").error_code == "model_not_allowed"
    assert other.providers["p-nano"].requests == []


def test_versions_carry_a_tier_and_a_new_version_keeps_the_current_one_unless_told_otherwise() -> (
    None
):
    w = World(nano=[])
    svc = AgentService(w.rig.env.agents)
    assert svc.current_version(OWNER, w.nano_agent).tier == "nano"
    kept = svc.create_version(OWNER, w.nano_agent, AgentVersionCreate(publish=True))
    assert (kept.version, kept.tier) == (2, "nano")
    raised = svc.create_version(
        OWNER, w.nano_agent, AgentVersionCreate(tier="worker", publish=True)
    )
    assert raised.tier == "worker" and w.rig.tasks.agent_tier(OWNER, w.nano_agent) == "worker"
    assert svc.get_version(OWNER, w.nano_agent, 1).tier == "nano"  # the old version never changed


def test_an_escalation_policy_without_usage_accounting_cannot_be_built() -> None:
    w = World(nano=[])
    with pytest.raises(ValueError, match="usage accounting"):
        TaskRunner(w.rig.tasks, w.rig.executor, w.rig.sandbox, model=w.gateway, escalation=w.policy)
    with pytest.raises(ValueError, match="out of range"):
        EscalationPolicy(lambda p, t: None, ALIASES, max_depth=9)


def test_the_tier_migration_is_insert_only_and_refuses_to_drop_real_tiers() -> None:
    from app.agents import tier_sql

    up = " ".join(s.sql for s in tier_sql.upgrade_statements())
    down = " ".join(s.sql for s in tier_sql.downgrade_statements())
    assert (
        "ADD COLUMN tier text NOT NULL DEFAULT 'worker'" in up and "'nano', 'worker', 'boss'" in up
    )
    assert "GRANT INSERT (tier)" in up and "UPDATE (tier)" not in up
    assert "tier <> 'worker'" in down and "DROP COLUMN tier" in down
