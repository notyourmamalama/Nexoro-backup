# ruff: noqa: E501
"""Model tiers and controlled escalation on a qualifying failure (real runner, gateway, task service).

Tier ids stay nano / worker / boss (stored on agent versions); "standard" is worker, "advanced" is boss."""

from typing import Any

import pytest
from pydantic import ValidationError

from app.agents.models import AgentVersionCreate
from app.agents.service import AgentService
from app.llm.contracts import ModelError, ModelStepSpec
from app.tasks.models import TaskCreate, TaskStatus
from tests.test_connectors import OWNER
from tests.test_escalation import World, children, say


def tier_task(w: World, agent: Any, **model: Any) -> Any:
    body = TaskCreate(
        title="t",
        agent_id=agent,
        steps=[{"title": "s", "input": {"model": {"prompt": "do it", **model}}}],
        max_attempts=4,
    )
    return w.rig.tasks.create(OWNER, body)


def advance(w: World) -> None:
    w.rig.env.clock.advance(seconds=600)  # past any retry backoff


def test_a_step_names_an_alias_or_a_tier_never_both_or_neither() -> None:
    assert ModelStepSpec(model="nano", prompt="p").tier is None
    assert ModelStepSpec(tier="worker", prompt="p").model is None
    for bad in ({"prompt": "p"}, {"model": "a", "tier": "nano", "prompt": "p"}):
        with pytest.raises(ValidationError):
            ModelStepSpec(**bad)


def test_default_behaviour_is_unchanged_an_alias_step_runs_at_that_alias_and_is_traced() -> None:
    w = World(nano=[say("hello")])
    task = w.task(w.nano_agent, "nano")
    assert w.run().outcome == "completed"
    out = w.out(task.id)
    assert (out["text"], out["tier"], out["alias"], out["provider"], "escalation" not in out) == (
        "hello",
        "nano",
        "nano",
        "p-nano",
        True,
    )


def test_a_tier_step_resolves_its_alias_from_configuration() -> None:
    w = World(nano=[say("cheap")])
    task = tier_task(w, w.nano_agent, tier="nano")
    assert w.run().outcome == "completed"
    out = w.out(task.id)
    assert (out["tier"], out["alias"]) == ("nano", "nano") and w.providers["p-nano"].requests[
        0
    ].model == "n-1"


def test_asking_for_a_stronger_tier_than_the_agents_own_is_refused_by_the_gateway() -> None:
    w = World(nano=[say("never")], worker=[say("never")])
    task = tier_task(w, w.nano_agent, tier="worker")  # a nano agent may not run at the worker tier
    report = w.run()
    assert (report.outcome, report.error_code) == ("failed", "model_tier_not_allowed")
    assert (
        w.providers["p-worker"].requests == []
        and w.rig.tasks.get(OWNER, task.id).status is TaskStatus.FAILED
    )


def test_a_task_keeps_the_tier_ceiling_of_the_agent_version_it_was_pinned_to() -> None:
    """Publishing a stronger version of the agent afterwards must not raise the ceiling of a task already pinned
    to the nano version: the gateway ceiling comes from the PINNED version, never the current one."""
    w = World(nano=[say("never")], worker=[say("never")])
    task = tier_task(w, w.nano_agent, tier="worker")  # created (and pinned) while the agent is nano
    AgentService(w.rig.env.agents).create_version(
        OWNER, w.nano_agent, AgentVersionCreate(tier="worker", publish=True)
    )
    assert (
        w.rig.tasks.agent_tier(OWNER, w.nano_agent) == "worker"
    )  # the agent itself is now a worker
    report = w.run()
    assert (report.outcome, report.error_code) == ("failed", "model_tier_not_allowed")
    assert w.providers["p-worker"].requests == []  # still refused before any provider
    assert w.rig.tasks.get(OWNER, task.id).status is TaskStatus.FAILED


def test_a_nano_step_hands_over_after_a_qualifying_failure_keeping_the_work_and_context() -> None:
    w = World(
        nano=[ModelError("rate_limited", True)] * 2,
        worker=[say("handled", 30, 12)],
        failure_after_attempts=2,
    )
    parent = tier_task(w, w.nano_agent, tier="nano")
    assert w.run().outcome == "retrying"  # attempt 1: the ordinary retry
    assert children(w, parent.id) == []
    advance(w)
    assert w.run().outcome == "completed"  # attempt 2: the failure qualifies, the step hands over
    out = w.out(parent.id)
    esc = out["escalation"]
    assert (esc["trigger"], esc["failure_code"], esc["from_tier"], esc["to_tier"]) == (
        "failure",
        "rate_limited",
        "nano",
        "worker",
    )
    assert (out["tier"], out["alias"]) == ("nano", "nano")
    [child] = children(w, parent.id)
    assert (
        child.input["escalation"]["trigger"] == "failure"
        and child.input["escalation"]["failure_code"] == "rate_limited"
    )
    assert (
        child.description == "do it" and child.parent_task_id == parent.id
    )  # the original request travels
    assert w.run().outcome == "completed"
    done = w.out(child.id)
    assert (done["text"], done["provider"], done["tier"]) == ("handled", "p-worker", "worker")
    assert w.tokens(child.id) == [
        ("model_input_tokens", "p-worker"),
        ("model_output_tokens", "p-worker"),
    ]


@pytest.mark.parametrize("code", ["provider_auth", "provider_rejected", "model_not_allowed"])
def test_a_non_retryable_failure_never_escalates(code: str) -> None:
    w = World(nano=[ModelError(code, False)], worker=[say("unused")], failure_after_attempts=1)
    task = tier_task(w, w.nano_agent, tier="nano")
    assert w.run().error_code == code
    assert children(w, task.id) == [] and w.providers["p-worker"].requests == []


def test_a_retryable_failure_the_policy_does_not_list_is_not_escalated() -> None:
    w = World(
        nano=[ModelError("some_transient_thing", True)] * 2,
        worker=[say("unused")],
        failure_after_attempts=1,
    )
    task = tier_task(w, w.nano_agent, tier="nano")
    assert w.run().outcome == "retrying"
    assert children(w, task.id) == [] and w.providers["p-worker"].requests == []


def test_the_first_failure_is_only_retried_not_escalated() -> None:
    w = World(
        nano=[ModelError("provider_unavailable", True), say("recovered")],
        worker=[say("unused")],
        failure_after_attempts=2,
    )
    task = tier_task(w, w.nano_agent, tier="nano")
    assert w.run().outcome == "retrying"
    advance(w)
    assert w.run().outcome == "completed" and w.out(task.id)["text"] == "recovered"
    assert children(w, task.id) == [] and w.providers["p-worker"].requests == []


def test_a_worker_tier_task_does_not_escalate_unless_the_policy_allows_its_tier() -> None:
    w = World(
        nano=[],
        worker=[ModelError("rate_limited", True)] * 2,
        boss=[say("unused")],
        failure_after_attempts=1,
    )
    task = tier_task(w, w.worker_agent, tier="worker")
    assert w.run().outcome == "retrying"
    assert children(w, task.id) == [] and w.providers["p-boss"].requests == []


def test_the_depth_limit_stops_a_failure_escalation_and_the_original_failure_stands() -> None:
    w = World(
        nano=[ModelError("rate_limited", True)],
        worker=[ModelError("rate_limited", True)] * 2,
        boss=[say("x")],
        escalating_tiers=frozenset({"nano", "worker"}),
        failure_after_attempts=1,
        max_depth=1,
    )
    parent = tier_task(w, w.nano_agent, tier="nano")
    assert w.run().outcome == "completed"  # nano -> worker child (depth 1, the limit)
    [mid] = children(w, parent.id)
    assert (
        w.run().outcome == "retrying"
    )  # the worker fails too, but depth 1 is the limit: ordinary retry
    assert children(w, mid.id) == [] and w.providers["p-boss"].requests == []


def test_an_exhausted_token_budget_stops_the_work_before_any_escalation() -> None:
    w = World(
        nano=[say("burn", 100, 100), ModelError("rate_limited", True)],
        worker=[say("x")],
        failure_after_attempts=1,
        token_budget=150,
    )
    two = TaskCreate(
        title="t",
        agent_id=w.nano_agent,
        max_attempts=4,
        steps=[
            {"title": "a", "input": {"model": {"tier": "nano", "prompt": "one"}}},
            {"title": "b", "input": {"model": {"tier": "nano", "prompt": "two"}}},
        ],
    )
    task = w.rig.tasks.create(OWNER, two)
    assert w.run().error_code == "token_budget_exhausted"  # step b never reaches the provider
    assert children(w, task.id) == [] and w.providers["p-worker"].requests == []


def test_there_is_at_most_one_failure_escalation_per_task_and_no_loop() -> None:
    w = World(
        nano=[ModelError("rate_limited", True)] * 4,
        worker=[ModelError("rate_limited", True)] * 4,
        boss=[say("done")],
        escalating_tiers=frozenset({"nano", "worker"}),
        failure_after_attempts=1,
        max_depth=2,
    )
    parent = tier_task(w, w.nano_agent, tier="nano")
    assert w.run().outcome == "completed"  # nano -> worker child
    [mid] = children(w, parent.id)
    assert w.run().outcome == "completed"  # the worker child fails the same way and hands to boss
    [top] = children(w, mid.id)
    assert (mid.depth, top.depth, top.agent_id) == (1, 2, w.boss_agent)
    assert w.run().outcome == "completed" and w.out(top.id)["tier"] == "boss"
    assert children(w, top.id) == [] and w.run().outcome == "idle"  # the top has nowhere to go
    assert len(children(w, parent.id)) == 1  # never a second child for the parent


def test_a_tier_step_without_configured_aliases_fails_closed() -> None:
    w = World(nano=[say("x")])
    w.runner._escalation = None  # no escalation policy: no tier aliases
    tier_task(w, w.nano_agent, tier="nano")
    assert w.run().error_code == "tier_alias_unconfigured" and w.providers["p-nano"].requests == []
