# ruff: noqa: E501
"""Hierarchical token budgets with atomic reservations, through the real usage service and the real
task runner, gateway, sandbox and usage accounting over the in-memory stores. Only the model
providers are scripted. The PostgreSQL side is in tests/test_pg_budgets.py."""

import json
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from app.agents.models import AgentCreate
from app.agents.service import AgentService
from app.core.security.contracts import PermissionDeniedError
from app.core.security.infrastructure import InfrastructureUnavailableError
from app.execution.runner import TaskRunner
from app.llm.contracts import ModelError
from app.tasks.models import TaskCreate, TaskStatus
from app.usage.budgets import (
    BudgetScope,
    ReservationRequest,
    ReservationStatus,
    ReserveResult,
)
from app.usage.models import Category, UsageCreate
from tests.test_connectors import MEMBER, OWNER, OWNER_B, VIEWER
from tests.test_escalation import World, children, escalate, say

DENIAL_KEYS = {"scope", "limit", "used", "reserved", "remaining", "requested", "resumable"}


class Cancelled(BaseException):  # noqa: N818 - stands for a cancellation: not an Exception
    pass


# ---------------------------------------------------------------------------- helpers


def req(
    key: str, tokens: int, agent: UUID, platform_limit: int | None = None, ttl: int = 300
) -> ReservationRequest:
    return ReservationRequest(
        key=key,
        task_id=uuid4(),
        agent_id=agent,
        step_id=uuid4(),
        attempt=1,
        turn=0,
        tokens=tokens,
        platform_limit=platform_limit,
        ttl_seconds=ttl,
    )


def reserve(
    w: World,
    key: str,
    tokens: int,
    agent: UUID | None = None,
    principal: Any = OWNER,
    platform_limit: int | None = None,
    ttl: int = 300,
) -> ReserveResult:
    return w.usage.reserve_tokens(
        principal, req(key, tokens, agent or w.nano_agent, platform_limit, ttl)
    )


def probe(
    w: World,
    tokens: int,
    agent: UUID | None = None,
    principal: Any = OWNER,
    platform_limit: int | None = None,
) -> ReserveResult:
    """Ask for ``tokens`` and give them straight back: what is still available, without holding it."""
    result = reserve(w, f"probe-{uuid4()}", tokens, agent, principal, platform_limit)
    if result.reservation is not None:
        w.usage.release_reservation(principal, result.reservation.key)
    return result


def spend(w: World, agent: UUID, tokens: int, principal: Any = OWNER) -> None:
    """Tokens already in the usage ledger (what the budgets count as used)."""
    w.usage.record(
        principal,
        UsageCreate(
            category=Category.MODEL_INPUT_TOKENS,
            quantity=Decimal(tokens),
            unit="token",
            source="it",
            idempotency_key=f"spend:{uuid4()}",
            agent_id=agent,
        ),
    )


def budgets(w: World, tenant: int | None = None, **agents: int) -> None:
    if tenant is not None:
        w.usage.set_token_budget(OWNER, BudgetScope.TENANT, None, tenant)
    for name, limit in agents.items():
        w.usage.set_token_budget(OWNER, BudgetScope.AGENT, getattr(w, f"{name}_agent"), limit)


def with_platform(w: World, limit: int | None) -> None:
    """Replace the world's runner with one that has a platform limit (same gateway and accounting)."""
    w.runner = TaskRunner(
        w.rig.tasks,
        w.rig.executor,
        w.rig.sandbox,
        usage=w.usage,
        model=w.gateway,
        escalation=w.policy,
        platform_token_limit=limit,
    )


def denial(w: World, task_id: UUID) -> dict[str, Any]:
    """The structured denial stored on the task AND on its failed step."""
    task = w.rig.tasks.get(OWNER, task_id)
    assert task.status is TaskStatus.FAILED and task.error_code == "token_budget_exhausted"
    assert task.error_message is not None
    body = json.loads(task.error_message)
    step_message = w.rig.tasks.steps(OWNER, task_id)[0].error_message
    assert step_message is not None and json.loads(step_message) == body
    assert body["resumable"] is False
    if body["scope"] == "platform":  # the platform totals include other tenants: no numbers
        assert set(body) == {"scope", "requested", "resumable"} and body["requested"] > 0
        return body  # type: ignore[no-any-return]
    assert DENIAL_KEYS <= set(body) <= DENIAL_KEYS | {"resets_at"}
    assert body.get("resets_at") is None  # lifetime limits: nothing resets
    assert body["remaining"] == max(0, body["limit"] - body["used"] - body["reserved"])
    return body  # type: ignore[no-any-return]


def other_tenant_agent(w: World) -> UUID:
    return (
        AgentService(w.rig.env.agents).create(OWNER_B, AgentCreate(name="b", instructions="i")).id
    )


# ---------------------------------------------------------------------------- the service: scopes and arithmetic


def test_with_no_budget_anywhere_nothing_is_reserved_and_nothing_is_written() -> None:
    w = World(nano=[])
    result = reserve(w, "k1", 1_000_000)
    assert (result.budgeted, result.reservation, result.denied, result.replayed) == (
        False,
        None,
        None,
        False,
    )
    assert w.usage.commit_reservation(OWNER, "k1", 5) is None  # no row exists to settle
    assert w.usage.token_budgets(OWNER) == []


def test_a_tenant_limit_grants_until_used_plus_reserved_plus_request_would_exceed_it() -> None:
    w = World(nano=[])
    budgets(w, tenant=100)
    first = reserve(w, "a", 60)
    assert first.budgeted and first.reservation is not None and first.denied is None
    assert (first.reservation.tokens, first.reservation.status, first.reservation.platform) == (
        60,
        ReservationStatus.RESERVED,
        False,
    )
    over = reserve(w, "b", 50)
    assert over.reservation is None
    assert over.denied is not None
    d = over.denied
    assert (d.scope, d.limit, d.used, d.reserved, d.remaining, d.requested, d.resumable) == (
        BudgetScope.TENANT,
        100,
        0,
        60,
        40,
        50,
        False,
    )
    exact = reserve(w, "c", 40)  # exactly what is left is granted
    assert exact.reservation is not None
    assert reserve(w, "d", 1).denied is not None  # and then nothing
    assert w.usage.token_budgets(OWNER)[0].token_limit == 100


def test_a_denied_reservation_writes_nothing_so_it_never_blocks_later_requests() -> None:
    w = World(nano=[])
    budgets(w, tenant=100)
    for i in range(5):
        assert reserve(w, f"big{i}", 101).denied is not None
    assert reserve(w, "fits", 100).reservation is not None  # nothing was held by the denials
    assert w.usage.commit_reservation(OWNER, "big0", 1) is None  # and no row exists for them


def test_used_is_the_model_token_ledger_and_only_that() -> None:
    w = World(nano=[])
    budgets(w, tenant=100)
    spend(w, w.nano_agent, 70)
    w.usage.record(  # other categories never count towards a TOKEN budget
        OWNER,
        UsageCreate(
            category=Category.EXTERNAL_API,
            quantity=Decimal(1_000_000),
            unit="request",
            source="it",
            idempotency_key="api",
        ),
    )
    denied = reserve(w, "x", 31).denied
    assert denied is not None and (denied.used, denied.reserved, denied.remaining) == (70, 0, 30)
    assert reserve(w, "y", 30).reservation is not None


def test_commit_settles_without_double_counting_with_the_ledger() -> None:
    w = World(nano=[])
    budgets(w, tenant=100)
    held = reserve(w, "a", 80).reservation
    assert held is not None
    spend(w, w.nano_agent, 30)  # what the call really used goes into the ledger first
    done = w.usage.commit_reservation(OWNER, "a", 30)
    assert done is not None and (done.status, done.actual_tokens, done.settled_at is not None) == (
        ReservationStatus.COMMITTED,
        30,
        True,
    )
    denied = reserve(w, "b", 71).denied  # used 30, reserved 0 (the committed one no longer holds)
    assert denied is not None and (denied.used, denied.reserved) == (30, 0)
    assert reserve(w, "c", 70).reservation is not None


def test_the_agent_limit_binds_only_that_agent_and_counts_only_its_own_usage() -> None:
    w = World(nano=[], worker=[])
    budgets(w, tenant=10_000, nano=100)
    spend(w, w.nano_agent, 40)
    spend(w, w.worker_agent, 5_000)  # another agent's usage does not count against nano's limit
    d = reserve(w, "a", 61, w.nano_agent).denied
    assert d is not None and (d.scope, d.limit, d.used, d.remaining) == (
        BudgetScope.AGENT,
        100,
        40,
        60,
    )
    assert reserve(w, "b", 60, w.nano_agent).reservation is not None
    assert reserve(w, "c", 4_000, w.worker_agent).reservation is not None  # unlimited agent


def test_two_agents_compete_for_one_tenant_budget() -> None:
    w = World(nano=[], worker=[])
    budgets(w, tenant=100)
    assert reserve(w, "n", 60, w.nano_agent).reservation is not None
    d = reserve(w, "w", 60, w.worker_agent).denied  # the other agent sees the same tenant pool
    assert d is not None and (d.scope, d.reserved, d.remaining) == (BudgetScope.TENANT, 60, 40)
    assert reserve(w, "w2", 40, w.worker_agent).reservation is not None


def test_the_first_blocking_scope_is_named_agent_then_tenant_then_platform() -> None:
    w = World(nano=[])
    budgets(w, tenant=50, nano=50)
    first = probe(w, 51, platform_limit=50).denied
    assert first is not None and first.scope is BudgetScope.AGENT
    w.usage.set_token_budget(OWNER, BudgetScope.AGENT, w.nano_agent, None)  # agent limit removed
    second = probe(w, 51, platform_limit=50).denied
    assert second is not None and second.scope is BudgetScope.TENANT
    w.usage.set_token_budget(OWNER, BudgetScope.TENANT, None, None)
    third = probe(w, 51, platform_limit=50).denied
    assert third is not None and third.scope is BudgetScope.PLATFORM
    assert probe(w, 50, platform_limit=50).reservation is not None  # nothing blocks 50


def test_a_denial_by_the_tenant_leaves_the_platform_counter_untouched() -> None:
    w = World(nano=[])
    budgets(w, tenant=10)
    assert reserve(w, "deny", 20, platform_limit=100).denied is not None
    b_agent = other_tenant_agent(w)
    assert reserve(w, "p1", 100, b_agent, OWNER_B, platform_limit=100).reservation is not None
    pb = reserve(w, "p2", 1, b_agent, OWNER_B, platform_limit=100)
    assert pb.denied is not None and pb.denied.scope is BudgetScope.PLATFORM
    assert pb.denied.used + pb.denied.reserved == 100  # only B's 100, not the denied 20


def test_platform_limit_is_an_aggregate_across_tenants() -> None:
    w = World(nano=[])
    b_agent = other_tenant_agent(w)
    a = reserve(w, "a", 60, platform_limit=100)
    assert a.reservation is not None and a.reservation.platform is True
    d = reserve(w, "b", 50, b_agent, OWNER_B, platform_limit=100).denied
    assert d is not None and (d.scope, d.limit, d.used, d.reserved, d.remaining, d.requested) == (
        BudgetScope.PLATFORM,
        100,
        0,
        60,
        40,
        50,
    )
    committed = w.usage.commit_reservation(OWNER, "a", 10)  # 10 really used: 90 are free again
    assert committed is not None and committed.actual_tokens == 10
    ok = reserve(w, "c", 90, b_agent, OWNER_B, platform_limit=100)
    assert ok.reservation is not None and ok.reservation.platform is True
    d2 = reserve(w, "d", 1, b_agent, OWNER_B, platform_limit=100).denied
    assert d2 is not None and (d2.used, d2.reserved, d2.remaining) == (10, 90, 0)
    released = w.usage.release_reservation(OWNER_B, "c")
    assert released is not None
    assert reserve(w, "e", 90, b_agent, OWNER_B, platform_limit=100).reservation is not None


def test_an_unbudgeted_request_with_a_platform_limit_none_is_not_counted_on_the_platform() -> None:
    w = World(nano=[])
    budgets(w, tenant=1_000)
    held = reserve(w, "a", 500).reservation  # a tenant limit only: no platform counting
    assert held is not None and held.platform is False
    assert reserve(w, "b", 1, platform_limit=500).reservation is not None  # the platform is empty


def test_expired_reservations_stop_counting_and_are_recovered() -> None:
    w = World(nano=[])
    budgets(w, tenant=100)
    assert reserve(w, "a", 100, ttl=10).reservation is not None
    assert reserve(w, "b", 1).denied is not None
    w.rig.env.clock.advance(seconds=11)  # the worker died: its hold lapses by itself
    assert reserve(w, "c", 100).reservation is not None
    assert w.usage.recover_abandoned(OWNER) == 1
    assert w.usage.recover_abandoned(OWNER) == 0  # idempotent
    late = w.usage.commit_reservation(OWNER, "a", 7)  # the call that was still running reports in
    assert late is not None and late.status is ReservationStatus.COMMITTED  # abandoned: it spent
    assert late.actual_tokens == 7
    kept = w.usage.commit_reservation(OWNER, "c", 100)
    assert (
        kept is not None and kept.status is ReservationStatus.COMMITTED
    )  # a live one is untouched


def test_recovery_releases_the_platform_hold_of_an_expired_reservation() -> None:
    w = World(nano=[])
    assert reserve(w, "a", 100, ttl=10, platform_limit=100).reservation is not None
    w.rig.env.clock.advance(seconds=11)
    # the platform counter is an aggregate: only recovery (or a settlement) gives the hold back
    assert reserve(w, "b", 100, platform_limit=100).denied is not None
    assert w.usage.recover_abandoned(OWNER) == 1
    assert reserve(w, "c", 100, platform_limit=100).reservation is not None
    assert reserve(w, "d", 1, platform_limit=100).denied is not None  # "a" was subtracted once
    assert w.usage.recover_abandoned(OWNER) == 0


def test_reserving_the_same_key_twice_returns_the_first_reservation_and_holds_once() -> None:
    w = World(nano=[])
    budgets(w, tenant=100)
    first = reserve(w, "same", 60)
    again = reserve(w, "same", 60)
    assert first.replayed is False and again.replayed is True
    assert first.reservation is not None and again.reservation is not None
    assert again.reservation.id == first.reservation.id
    assert reserve(w, "other", 40).reservation is not None  # held once: 40 are left
    w.usage.commit_reservation(OWNER, "same", 10)
    settled = reserve(w, "same", 60)  # whatever its status, before any limit check
    assert settled.replayed is True and settled.reservation is not None
    assert settled.reservation.status is ReservationStatus.COMMITTED


def test_commit_and_release_are_idempotent_and_never_undo_each_other() -> None:
    w = World(nano=[])
    budgets(w, tenant=100)
    reserve(w, "a", 50)
    first = w.usage.commit_reservation(OWNER, "a", 20)
    second = w.usage.commit_reservation(OWNER, "a", 99)  # a repeat: unchanged
    assert first is not None and second is not None
    assert (second.status, second.actual_tokens, second.settled_at) == (
        ReservationStatus.COMMITTED,
        20,
        first.settled_at,
    )
    after = w.usage.release_reservation(OWNER, "a")  # already committed: unchanged
    assert after is not None and after.status is ReservationStatus.COMMITTED
    reserve(w, "b", 50)
    r1 = w.usage.release_reservation(OWNER, "b", "call_failed")
    r2 = w.usage.release_reservation(OWNER, "b", "again")
    assert r1 is not None and r2 is not None
    assert (r2.status, r2.release_reason) == (ReservationStatus.RELEASED, "call_failed")
    late = w.usage.commit_reservation(OWNER, "b", 5)  # released then committed: unchanged
    assert late is not None and late.status is ReservationStatus.RELEASED
    assert reserve(w, "c", 100).reservation is not None  # nothing is held by either


def test_unknown_keys_settle_to_none_and_another_tenants_key_is_unknown() -> None:
    w = World(nano=[])
    budgets(w, tenant=100)
    assert reserve(w, "mine", 10).reservation is not None
    assert w.usage.commit_reservation(OWNER, "nope", 1) is None
    assert w.usage.release_reservation(OWNER, "nope") is None
    assert w.usage.commit_reservation(OWNER_B, "mine", 1) is None
    assert w.usage.release_reservation(OWNER_B, "mine") is None
    mine = w.usage.release_reservation(OWNER, "mine")
    assert mine is not None and mine.status is ReservationStatus.RELEASED  # untouched by B


def test_tenants_are_isolated_limits_reservations_keys_and_recovery() -> None:
    w = World(nano=[])
    b_agent = other_tenant_agent(w)
    budgets(w, tenant=10)
    assert reserve(w, "k", 10).reservation is not None
    assert reserve(w, "k", 10).replayed  # the same key in tenant A
    b = reserve(w, "k", 1_000_000, b_agent, OWNER_B)  # tenant B: no budget, its own "k"
    assert (b.budgeted, b.replayed, b.reservation) == (False, False, None)
    assert w.usage.token_budgets(OWNER_B) == []
    w.usage.set_token_budget(OWNER_B, BudgetScope.TENANT, None, 5)
    assert reserve(w, "k", 5, b_agent, OWNER_B).reservation is not None  # same key, other tenant
    w.rig.env.clock.advance(seconds=301)
    assert w.usage.recover_abandoned(OWNER_B) == 1  # only B's own
    assert w.usage.recover_abandoned(OWNER) == 1


def test_only_an_owner_changes_limits_and_the_shape_is_validated() -> None:
    w = World(nano=[])
    for who in (MEMBER, VIEWER):
        with pytest.raises(PermissionDeniedError):
            w.usage.set_token_budget(who, BudgetScope.TENANT, None, 10)
    assert w.usage.token_budgets(OWNER) == []
    with pytest.raises(ValueError):  # noqa: PT011
        w.usage.set_token_budget(OWNER, BudgetScope.TENANT, w.nano_agent, 10)
    with pytest.raises(ValueError):  # noqa: PT011
        w.usage.set_token_budget(OWNER, BudgetScope.AGENT, None, 10)
    with pytest.raises(ValueError):  # noqa: PT011
        w.usage.set_token_budget(OWNER, BudgetScope.EXECUTION, None, 10)
    with pytest.raises(ValueError):  # noqa: PT011
        w.usage.set_token_budget(OWNER, BudgetScope.TENANT, None, 0)
    w.usage.set_token_budget(OWNER, BudgetScope.TENANT, None, 10)
    w.usage.set_token_budget(OWNER, BudgetScope.TENANT, None, 20)  # replaced, never duplicated
    w.usage.set_token_budget(OWNER, BudgetScope.AGENT, w.nano_agent, 5)
    listed = {(b.scope, b.agent_id, b.token_limit) for b in w.usage.token_budgets(MEMBER)}
    assert listed == {(BudgetScope.TENANT, None, 20), (BudgetScope.AGENT, w.nano_agent, 5)}
    w.usage.set_token_budget(OWNER, BudgetScope.TENANT, None, None)
    w.usage.set_token_budget(OWNER, BudgetScope.AGENT, w.nano_agent, None)
    assert w.usage.token_budgets(OWNER) == []
    assert reserve(w, "free", 10**9).budgeted is False  # removed: unlimited again
    with pytest.raises(PermissionDeniedError):
        reserve(w, "v", 1, principal=VIEWER)


def test_a_reservation_request_is_validated() -> None:
    agent = uuid4()
    for bad in (
        {"key": "has space"},
        {"key": ""},
        {"key": "x" * 201},
        {"tokens": 0},
        {"tokens": 10**9 + 1},
        {"attempt": 0},
        {"turn": -1},
        {"ttl_seconds": 0},
        {"ttl_seconds": 3601},
        {"platform_limit": 0},
        {"unknown_field": 1},
    ):
        base: dict[str, Any] = {
            "key": "k",
            "task_id": uuid4(),
            "agent_id": agent,
            "step_id": uuid4(),
            "attempt": 1,
            "turn": 0,
            "tokens": 1,
        }
        with pytest.raises(ValidationError):
            ReservationRequest(**{**base, **bad})


# ---------------------------------------------------------------------------- the runner


def test_without_any_budget_the_runner_behaves_as_before() -> None:
    w = World(nano=[say("a", 10, 5)])
    task = w.task(w.nano_agent, "nano", max_tokens=50)
    assert w.run().outcome == "completed"
    assert [r.max_tokens for r in w.providers["p-nano"].requests] == [50]  # not clamped
    assert w.rig.tasks.get(OWNER, task.id).status is TaskStatus.COMPLETED
    assert reserve(w, "after", 10**9).budgeted is False  # and no reservation row was ever made


def test_a_successful_call_is_reserved_recorded_then_committed_with_the_actual_tokens() -> None:
    w = World(nano=[say("a", 11, 7)])
    budgets(w, tenant=10_000)
    task = w.task(w.nano_agent, "nano", max_tokens=50)
    assert w.run().outcome == "completed"
    step = w.rig.tasks.steps(OWNER, task.id)[0]
    key = f"call:{task.id}:1:{step.id}:0"
    stored = w.usage.commit_reservation(OWNER, key, 999_999)  # a repeat of the commit: unchanged
    assert stored is not None
    assert (stored.status, stored.actual_tokens, stored.platform) == (
        ReservationStatus.COMMITTED,
        18,
        False,
    )
    assert (stored.task_id, stored.agent_id, stored.tokens >= 50) == (task.id, w.nano_agent, True)
    assert (stored.expires_at - stored.created_at).total_seconds() == 900
    ledger = w.tokens(task.id)
    assert ledger == [("model_input_tokens", "p-nano"), ("model_output_tokens", "p-nano")]
    left = probe(w, 10_000 - 18)  # the ledger counts 18, the reservation holds nothing
    assert left.reservation is not None
    assert probe(w, 10_000 - 17).denied is not None


def test_an_exhausted_tenant_budget_ends_the_step_with_a_structured_denial_before_any_call() -> (
    None
):
    w = World(nano=[say("never", 1, 1)])
    budgets(w, tenant=40)
    task = w.task(w.nano_agent, "nano", max_tokens=50)
    report = w.run()
    assert (report.outcome, report.error_code) == ("failed", "token_budget_exhausted")
    assert w.providers["p-nano"].requests == []  # the provider was never reached
    body = denial(w, task.id)
    assert (body["scope"], body["limit"], body["used"], body["reserved"], body["remaining"]) == (
        "tenant",
        40,
        0,
        0,
        40,
    )
    assert body["requested"] > 50  # the call's output allowance plus the estimated prompt


def test_the_budget_is_consumed_across_steps_and_the_second_call_is_denied_with_real_numbers() -> (
    None
):
    w = World(nano=[say("a", 400, 50), say("never", 1, 1)])
    budgets(w, tenant=600)  # a call reserves its output allowance plus a (high) prompt estimate
    steps = [
        {
            "title": f"s{i}",
            "input": {"model": {"model": "nano", "prompt": f"p{i}", "max_tokens": 50}},
        }
        for i in range(2)
    ]
    task = w.rig.tasks.create(OWNER, TaskCreate(title="t", agent_id=w.nano_agent, steps=steps))
    report = w.run()
    assert (report.outcome, report.error_code) == ("failed", "token_budget_exhausted")
    assert len(w.providers["p-nano"].requests) == 1
    stored = w.rig.tasks.get(OWNER, task.id)
    assert stored.error_message is not None
    body = json.loads(stored.error_message)
    assert (body["scope"], body["limit"], body["used"], body["reserved"], body["remaining"]) == (
        "tenant",
        600,
        450,
        0,
        150,
    )
    assert body["requested"] > body["remaining"] and body["resumable"] is False
    assert probe(w, 150).reservation is not None  # nothing was left reserved by either call
    assert probe(w, 151).denied is not None


def test_an_agent_budget_stops_that_agent_and_not_its_neighbour() -> None:
    w = World(nano=[say("never", 1, 1)], worker=[say("fine", 5, 5)])
    budgets(w, tenant=100_000, nano=40)
    stopped = w.task(w.nano_agent, "nano", max_tokens=50)
    assert w.run().error_code == "token_budget_exhausted"
    body = denial(w, stopped.id)
    assert (body["scope"], body["limit"], body["used"]) == ("agent", 40, 0)
    ok = w.task(w.worker_agent, "worker", max_tokens=50)
    assert w.run().outcome == "completed"
    assert w.rig.tasks.get(OWNER, ok.id).status is TaskStatus.COMPLETED
    assert w.providers["p-nano"].requests == []


def test_the_scope_named_in_the_denial_follows_the_check_order() -> None:
    w = World(nano=[say("never", 1, 1)])
    with_platform(w, 40)
    budgets(w, tenant=40, nano=40)
    task = w.task(w.nano_agent, "nano", max_tokens=50)
    assert w.run().error_code == "token_budget_exhausted"
    assert denial(w, task.id)["scope"] == "agent"
    w.usage.set_token_budget(OWNER, BudgetScope.AGENT, w.nano_agent, None)
    again = w.task(w.nano_agent, "nano", max_tokens=50)
    assert w.run().error_code == "token_budget_exhausted"
    assert denial(w, again.id)["scope"] == "tenant"


def test_two_agents_share_one_tenant_budget_through_the_runner() -> None:
    w = World(nano=[say("one", 400, 50)], worker=[say("never", 1, 1)])
    budgets(w, tenant=530)  # 80 left: under the worker prompt estimate, no room to shrink
    first = w.task(w.nano_agent, "nano", max_tokens=100)
    assert w.run().outcome == "completed"  # 450 used
    second = w.task(w.worker_agent, "worker", max_tokens=100)
    assert w.run().error_code == "token_budget_exhausted"
    body = denial(w, second.id)
    assert (body["scope"], body["limit"], body["used"], body["remaining"]) == (
        "tenant",
        530,
        450,
        80,
    )
    assert w.providers["p-worker"].requests == []
    assert w.rig.tasks.get(OWNER, first.id).status is TaskStatus.COMPLETED


def test_the_platform_limit_stops_a_model_call_and_reveals_no_totals() -> None:
    w = World(nano=[say("never", 1, 1)])
    with_platform(w, 40)
    task = w.task(w.nano_agent, "nano", max_tokens=50)
    assert w.run().error_code == "token_budget_exhausted"
    body = denial(w, task.id)
    assert body == {"scope": "platform", "requested": body["requested"], "resumable": False}
    assert w.providers["p-nano"].requests == []


def test_the_platform_counters_follow_committed_calls_and_released_ones() -> None:
    w = World(nano=[say("a", 20, 10), ModelError("rate_limited", True)], failure_codes=frozenset())
    with_platform(w, 10_000)
    ok = w.task(w.nano_agent, "nano", max_tokens=50)
    assert w.run().outcome == "completed"
    failing = w.task(w.nano_agent, "nano", max_tokens=50)
    assert w.run().outcome == "retrying"  # the failed call's hold was given back
    assert failing.id != ok.id
    d = reserve(w, "all", 10_000 - 29, platform_limit=10_000).denied  # 30 really used
    assert d is not None and (d.scope, d.used, d.reserved) == (BudgetScope.PLATFORM, 30, 0)
    assert reserve(w, "rest", 10_000 - 30, platform_limit=10_000).reservation is not None


def test_a_provider_failure_releases_the_reservation_and_the_retry_is_accounted_once() -> None:
    w = World(
        nano=[say("a", 40, 20), ModelError("rate_limited", True), say("b", 5, 5)],
        failure_codes=frozenset(),
    )
    budgets(w, tenant=1_000)
    steps = [
        {
            "title": f"s{i}",
            "input": {"model": {"model": "nano", "prompt": f"p{i}", "max_tokens": 50}},
        }
        for i in range(2)
    ]
    task = w.rig.tasks.create(
        OWNER, TaskCreate(title="t", agent_id=w.nano_agent, max_attempts=3, steps=steps)
    )
    assert w.run().outcome == "retrying"  # call 1 ok (60), call 2 failed
    assert probe(w, 940).reservation is not None  # the failed call holds nothing
    w.rig.env.clock.advance(seconds=600)
    assert w.run().outcome == "completed"
    assert w.rig.tasks.get(OWNER, task.id).attempts == 2
    assert probe(w, 1_000 - 70).reservation is not None  # 60 + 10, no leaked holds
    assert probe(w, 1_000 - 69).denied is not None


def test_an_unexpected_provider_exception_also_releases() -> None:
    w = World(nano=[])
    budgets(w, tenant=500)

    class Boom:
        name = "scripted"

        def complete(self, request: Any) -> Any:
            raise RuntimeError("provider bug")

    w.providers["p-nano"] = Boom()  # type: ignore[assignment]
    w.task(w.nano_agent, "nano", max_tokens=50)
    assert w.run().error_code == "model_error"
    assert probe(w, 500).reservation is not None


def test_a_cancellation_releases_the_reservation_and_propagates() -> None:
    w = World(nano=[])
    budgets(w, tenant=500)

    class Gone:
        name = "scripted"

        def complete(self, request: Any) -> Any:
            raise Cancelled

    w.providers["p-nano"] = Gone()  # type: ignore[assignment]
    w.task(w.nano_agent, "nano", max_tokens=50)
    with pytest.raises(Cancelled):
        w.run()
    assert probe(w, 500).reservation is not None  # the tokens were given back


def test_a_ledger_failure_after_the_answer_keeps_the_reservation_until_it_expires() -> None:
    w = World(nano=[say("a", 10, 10)])
    budgets(w, tenant=500)


def test_when_the_budget_store_is_down_the_step_fails_closed_and_retryable() -> None:
    w = World(nano=[say("never", 1, 1)])
    budgets(w, tenant=500)

    def down(*a: Any, **k: Any) -> Any:
        raise InfrastructureUnavailableError("database")  # type: ignore[arg-type]

    w.repo.reserve = down  # type: ignore[method-assign]
    w.task(w.nano_agent, "nano", max_tokens=50)
    report = w.run()
    assert (report.outcome, report.error_code) == ("retrying", "usage_unavailable")
    assert w.providers["p-nano"].requests == []  # spending is never unmetered


def test_an_escalated_child_counts_against_the_tenant_even_after_the_parent_finished() -> None:
    w = World(nano=[escalate(i=250, o=50)], worker=[say("never", 1, 1)])
    budgets(w, tenant=380)  # 300 used: the 80 left are under the child prompt estimate, no room
    parent = w.task(w.nano_agent, "nano", max_tokens=50)
    assert w.run().outcome == "completed"  # parent done: 300 spent
    [child] = children(w, parent.id)
    assert w.rig.tasks.get(OWNER, parent.id).status is TaskStatus.COMPLETED
    assert w.run().error_code == "token_budget_exhausted"
    body = denial(w, child.id)
    assert (body["scope"], body["limit"], body["used"]) == ("tenant", 380, 300)
    assert w.providers["p-worker"].requests == []


def test_child_usage_counts_for_the_tenant_and_for_the_childs_own_agent_only() -> None:
    w = World(nano=[escalate(i=10, o=5)], worker=[say("deep", 30, 12)])
    budgets(w, tenant=5_000)
    parent = w.task(w.nano_agent, "nano", max_tokens=50)
    assert w.run().outcome == "completed"
    [child] = children(w, parent.id)
    assert w.run().outcome == "completed"
    assert w.rig.tasks.get(OWNER, child.id).status is TaskStatus.COMPLETED
    # tenant: 15 (parent) + 42 (child) = 57
    assert probe(w, 5_000 - 57).reservation is not None
    assert probe(w, 5_000 - 56).denied is not None
    # agents: the parent's tokens belong to nano, the child's to the worker
    budgets(w, nano=100, worker=100)
    assert probe(w, 85, w.nano_agent).reservation is not None
    d_nano = probe(w, 86, w.nano_agent).denied
    assert d_nano is not None and (d_nano.scope, d_nano.used) == (BudgetScope.AGENT, 15)
    assert probe(w, 58, w.worker_agent).reservation is not None
    d_worker = probe(w, 59, w.worker_agent).denied
    assert d_worker is not None and (d_worker.scope, d_worker.used) == (BudgetScope.AGENT, 42)


def test_the_per_execution_budget_still_applies_next_to_the_new_scopes() -> None:
    w = World(nano=[say("a", 60, 40), say("never", 1, 1)], token_budget=100)
    budgets(w, tenant=100_000)
    steps = [
        {
            "title": f"s{i}",
            "input": {"model": {"model": "nano", "prompt": f"p{i}", "max_tokens": 50}},
        }
        for i in range(2)
    ]
    task = w.rig.tasks.create(OWNER, TaskCreate(title="t", agent_id=w.nano_agent, steps=steps))
    report = w.run()
    assert (report.outcome, report.error_code) == ("failed", "token_budget_exhausted")
    assert len(w.providers["p-nano"].requests) == 1  # stopped by the execution limit: 100 of 100
    assert w.rig.tasks.get(OWNER, task.id).status is TaskStatus.FAILED
    assert probe(w, 100_000 - 100).reservation is not None  # and nothing is left held


def test_a_runner_with_a_platform_limit_needs_usage_accounting_and_a_positive_limit() -> None:
    w = World(nano=[])
    with pytest.raises(ValueError):  # noqa: PT011
        TaskRunner(
            w.rig.tasks, w.rig.executor, w.rig.sandbox, model=w.gateway, platform_token_limit=10
        )
    with pytest.raises(ValueError):  # noqa: PT011
        TaskRunner(
            w.rig.tasks, w.rig.executor, w.rig.sandbox, usage=w.usage, platform_token_limit=0
        )


def test_a_denial_that_leaves_room_for_a_smaller_answer_shrinks_the_call_and_proceeds() -> None:
    w = World(nano=[say("small", 5, 5)])
    budgets(w, tenant=300)  # the call asks for 100 output tokens; about 219 of the 300 are prompt
    task = w.task(w.nano_agent, "nano", max_tokens=100)
    assert w.run().outcome == "completed"
    [request] = w.providers["p-nano"].requests
    assert 1 <= request.max_tokens < 100  # the provider saw the reduced allowance
    step = w.rig.tasks.steps(OWNER, task.id)[0]
    stored = w.usage.commit_reservation(OWNER, f"call:{task.id}:1:{step.id}:0", 1)
    assert stored is not None and stored.status is ReservationStatus.COMMITTED
    assert stored.tokens == 300  # the reservation fits the limit exactly: estimate + shrunk output


def test_a_denial_with_no_room_for_any_answer_is_not_shrunk() -> None:
    w = World(nano=[say("never", 1, 1)])
    budgets(w, tenant=200)  # below the prompt estimate alone
    w.task(w.nano_agent, "nano", max_tokens=100)
    assert w.run().error_code == "token_budget_exhausted"
    assert w.providers["p-nano"].requests == []


def test_a_denial_caused_only_by_in_flight_reservations_is_retryable() -> None:
    w = World(nano=[say("later", 5, 5)])
    budgets(w, tenant=600)
    assert reserve(w, "hold", 400).reservation is not None  # another call still in flight
    task = w.task(w.nano_agent, "nano", max_tokens=50)
    report = w.run()
    assert (report.outcome, report.error_code) == ("retrying", "token_budget_exhausted")
    assert w.rig.tasks.get(OWNER, task.id).status is TaskStatus.RETRYING
    assert w.providers["p-nano"].requests == []
    w.usage.release_reservation(OWNER, "hold")  # it settled: nothing is exhausted
    w.rig.env.clock.advance(seconds=600)
    assert w.run().outcome == "completed"


def test_a_permanently_exhausted_budget_is_not_retryable_even_with_other_holds() -> None:
    w = World(nano=[say("never", 1, 1)])
    budgets(w, tenant=600)
    spend(w, w.nano_agent, 400)  # used 400 + the call's 269 > 600 whatever settles
    assert reserve(w, "hold", 100).reservation is not None
    task = w.task(w.nano_agent, "nano", max_tokens=50)
    assert w.run().outcome == "failed"
    assert denial(w, task.id)["used"] == 400


def test_a_replayed_reservation_that_is_already_settled_never_lets_the_call_run() -> None:
    w = World(nano=[say("never", 1, 1)])
    budgets(w, tenant=10_000)
    task = w.task(w.nano_agent, "nano", max_tokens=50)
    step = w.rig.tasks.steps(OWNER, task.id)[0]
    key = f"call:{task.id}:1:{step.id}:0"
    pre = ReservationRequest(
        key=key,
        task_id=task.id,
        agent_id=w.nano_agent,
        step_id=step.id,
        attempt=1,
        turn=0,
        tokens=10,
    )
    assert w.usage.reserve_tokens(OWNER, pre).reservation is not None
    assert w.usage.commit_reservation(OWNER, key, 5) is not None
    report = w.run()
    assert (report.outcome, report.error_code) == ("retrying", "usage_unavailable")
    assert w.providers["p-nano"].requests == []  # never called with nothing held


def test_the_input_estimate_counts_utf8_bytes() -> None:
    def requested(prompt: str) -> int:
        w = World(nano=[say()])
        budgets(w, tenant=1)
        t = w.task(w.nano_agent, "nano", max_tokens=50, prompt=prompt)
        w.run()
        return int(denial(w, t.id)["requested"])

    assert requested("\u00e9" * 300) - requested("e" * 300) == 100  # 600 bytes vs 300, 3 per token
