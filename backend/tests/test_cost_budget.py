# ruff: noqa: E501
"""Per-execution cost accounting and budget enforcement (real runner, gateway, usage accounting)."""

import json
from decimal import Decimal
from typing import Any

import pytest

from app.execution.runner import TaskRunner
from app.llm.config import (
    KEY_VARIABLES_VARIABLE,
    PRICE_BOOK_VARIABLE,
    ROUTES_VARIABLE,
    TOKEN_BUDGET_VARIABLE,
    ModelConfigError,
    load_model_settings,
)
from app.llm.contracts import ModelError
from app.tasks.models import TaskCreate, TaskStatus
from app.usage.models import Category, PriceBook, PricePoint, UsageFilter
from app.usage.service import UsageService
from tests.test_connectors import OWNER
from tests.test_escalation import World, children, escalate, say

BOOK = PriceBook(
    version="v1",
    source="test list",
    prices=(
        PricePoint(
            category=Category.MODEL_INPUT_TOKENS,
            unit="token",
            unit_price=Decimal("0.000001"),
            currency="USD",
        ),
        PricePoint(
            category=Category.MODEL_OUTPUT_TOKENS,
            unit="token",
            unit_price=Decimal("0.000005"),
            currency="USD",
            provider="p-nano",
        ),
    ),
)


def budgeted(w: World, budget: int | None, book: PriceBook | None = None) -> None:
    """Replace the world's runner with one that has a per-execution budget (and optional prices)."""
    w.usage = UsageService(w.repo, w.rig.env.task_repo, price_book=book)
    w.runner = TaskRunner(
        w.rig.tasks,
        w.rig.executor,
        w.rig.sandbox,
        usage=w.usage,
        model=w.gateway,
        token_budget=budget,
    )


def steps(n: int, alias: str = "nano") -> list[dict[str, Any]]:
    return [
        {"title": f"s{i}", "input": {"model": {"model": alias, "prompt": f"p{i}"}}}
        for i in range(n)
    ]


def model_records(w: World, task_id: Any) -> list[Any]:
    return [
        r for r in w.repo._records if r.task_id == task_id and r.category.value.startswith("model_")
    ]


def test_every_model_call_records_provider_model_tokens_and_attribution() -> None:
    w = World(nano=[say("hi", 11, 7)])
    task = w.task(w.nano_agent, "nano")
    assert w.run().outcome == "completed"
    by = {r.category: r for r in model_records(w, task.id)}
    inp, out = by[Category.MODEL_INPUT_TOKENS], by[Category.MODEL_OUTPUT_TOKENS]
    assert (inp.quantity, out.quantity) == (11, 7) and inp.unit == out.unit == "token"
    assert (inp.provider, inp.resource_id) == ("p-nano", "m")  # the provider and the ACTUAL model
    assert (inp.tenant_id, inp.task_id, inp.agent_id) == (
        OWNER.tenant.tenant_id,
        task.id,
        w.nano_agent,
    )
    assert (
        inp.provenance["alias"] == "nano"
        and inp.provenance["total_tokens"] == 18 == out.provenance["total_tokens"]
    )
    assert (
        inp.cost_amount is None and out.cost_amount is None
    )  # tokens are counted, money is never invented


def test_without_a_price_book_cost_is_unknown_never_zero() -> None:
    w = World(nano=[say("hi", 11, 7)])
    task = w.task(w.nano_agent, "nano")
    w.run()
    assert all(w.usage.estimates(OWNER, r.id) == [] for r in model_records(w, task.id))
    rows = [
        r
        for r in w.usage.summary(
            OWNER,
            UsageFilter(task_id=task.id),
        )
        if r.category.value.startswith("model_")
    ]
    assert rows and all(r.unpriced_records == r.records and r.costs == [] for r in rows)


def test_a_price_book_adds_an_estimate_per_priced_record_and_leaves_unpriced_ones_unknown() -> None:
    w = World(nano=[say("hi", 1000, 200)])
    budgeted(w, None, BOOK)
    task = w.task(w.nano_agent, "nano")
    assert w.run().outcome == "completed"
    by = {r.category: r for r in model_records(w, task.id)}
    [est_in] = w.usage.estimates(OWNER, by[Category.MODEL_INPUT_TOKENS].id)
    assert (est_in.amount, est_in.currency, est_in.pricing_version) == (
        Decimal("0.001"),
        "USD",
        "v1",
    )
    [est_out] = w.usage.estimates(OWNER, by[Category.MODEL_OUTPUT_TOKENS].id)  # priced for p-nano
    assert est_out.amount == Decimal("0.001")
    other = World(
        nano=[], worker=[say("hi", 1000, 200)]
    )  # a provider the book does not price for output
    budgeted(other, None, BOOK)
    t2 = other.task(other.worker_agent, "worker")
    other.run()
    out2 = {r.category: r for r in model_records(other, t2.id)}[Category.MODEL_OUTPUT_TOKENS]
    assert other.usage.estimates(OWNER, out2.id) == []  # no price: unknown, not zero


def test_a_budget_applies_without_any_escalation_policy_and_clamps_output_to_what_is_left() -> None:
    w = World(nano=[say("a", 60, 30), say("b", 5, 5), say("c", 1, 1)])
    budgeted(w, 100)
    task = w.rig.tasks.create(OWNER, TaskCreate(title="t", agent_id=w.nano_agent, steps=steps(3)))
    report = w.run()
    asked = [r.max_tokens for r in w.providers["p-nano"].requests]
    assert asked == [100, 10]  # the second call may only ask for the 10 tokens left
    assert (report.outcome, report.error_code) == (
        "failed",
        "token_budget_exhausted",
    )  # 100 spent: no third call
    assert (
        len(w.providers["p-nano"].requests) == 2
        and w.rig.tasks.get(OWNER, task.id).status is TaskStatus.FAILED
    )


def test_retries_share_one_budget() -> None:
    w = World(
        nano=[say("a", 40, 20), ModelError("rate_limited", True), say("b", 5, 5)],
        failure_codes=frozenset(),
    )
    budgeted(w, 100)
    task = w.rig.tasks.create(
        OWNER, TaskCreate(title="t", agent_id=w.nano_agent, max_attempts=3, steps=steps(2))
    )
    assert w.run().outcome == "retrying"
    w.rig.env.clock.advance(seconds=600)
    assert w.run().outcome == "completed"
    assert [r.max_tokens for r in w.providers["p-nano"].requests] == [
        100,
        40,
        40,
    ]  # attempt 2 saw the 60 already spent
    assert sum(int(r.quantity) for r in model_records(w, task.id)) == 70


def test_an_escalated_child_cannot_bypass_the_original_budget() -> None:
    w = World(
        nano=[escalate(i=30, o=20)],
        worker=[say("deep", 5, 5), say("never", 1, 1)],
        token_budget=100,
    )
    parent = w.task(w.nano_agent, "nano")
    assert w.run().outcome == "completed"
    [child] = children(w, parent.id)
    assert w.run().outcome == "completed"
    assert (
        w.providers["p-worker"].requests[0].max_tokens == 50
    )  # the parent's 50 tokens already count
    assert w.out(child.id)["text"] == "deep"


def test_when_usage_cannot_be_recorded_a_budgeted_run_stops_instead_of_spending_unmetered() -> None:
    w = World(nano=[say("a", 10, 10), say("b", 10, 10)])
    budgeted(w, 1000)

    def broken(*a: Any, **k: Any) -> Any:
        raise RuntimeError("ledger down")

    w.repo.insert = broken  # type: ignore[method-assign]
    w.rig.tasks.create(OWNER, TaskCreate(title="t", agent_id=w.nano_agent, steps=steps(1)))
    report = w.run()
    assert (report.outcome, report.error_code) == ("retrying", "usage_unavailable")
    unbudgeted = World(nano=[say("a", 10, 10)])
    unbudgeted.repo.insert = broken  # type: ignore[method-assign]
    unbudgeted.task(unbudgeted.nano_agent, "nano")
    assert unbudgeted.run().outcome in (
        "completed",
        "retrying",
    )  # accounting stays optional without a budget


def test_a_runner_with_a_budget_needs_usage_accounting() -> None:
    w = World(nano=[])
    with pytest.raises(ValueError, match="usage accounting"):
        TaskRunner(w.rig.tasks, w.rig.executor, w.rig.sandbox, model=w.gateway, token_budget=10)
    with pytest.raises(ValueError, match="positive"):
        TaskRunner(w.rig.tasks, w.rig.executor, w.rig.sandbox, usage=w.usage, token_budget=0)


def routes_env(**extra: str) -> dict[str, str]:
    return {
        ROUTES_VARIABLE: json.dumps(
            {"nano": [{"provider": "anthropic", "model": "m", "tier": "nano"}]}
        ),
        KEY_VARIABLES_VARIABLE: json.dumps({"anthropic": "K"}),
        **extra,
    }


def test_budget_and_price_book_come_from_configuration_and_bad_values_are_refused() -> None:
    book = {
        "version": "v1",
        "source": "list",
        "prices": [
            {
                "category": "model_input_tokens",
                "unit": "token",
                "unit_price": "0.000001",
                "currency": "USD",
            }
        ],
    }
    settings = load_model_settings(
        routes_env(**{TOKEN_BUDGET_VARIABLE: "5000", PRICE_BOOK_VARIABLE: json.dumps(book)})
    )
    assert (
        settings is not None and settings.token_budget == 5000 and settings.price_book is not None
    )
    assert settings.price_book.prices[0].unit_price == Decimal("0.000001")
    none = load_model_settings(routes_env())
    assert (
        none is not None and none.token_budget is None and none.price_book is None
    )  # absent: unknown, not zero
    for bad in (
        {TOKEN_BUDGET_VARIABLE: "-3"},
        {TOKEN_BUDGET_VARIABLE: "lots"},
        {PRICE_BOOK_VARIABLE: "{not json"},
        {
            PRICE_BOOK_VARIABLE: json.dumps(
                {"version": "v", "source": "s", "prices": [{"category": "bogus"}]}
            )
        },
    ):
        with pytest.raises(ModelConfigError):
            load_model_settings(routes_env(**bad))
