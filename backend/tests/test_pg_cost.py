# ruff: noqa: E501, F811
"""Model-call accounting and cost estimates persisted in a REAL PostgreSQL (marker pgreal)."""

from decimal import Decimal

import pytest

from app.usage.models import Category, PriceBook, PricePoint, UsageFilter
from app.usage.service import UsageService
from tests.pg_support import principal_of, rows
from tests.test_pg_integration import Stack, pg_cluster, stack  # noqa: F401 - the shared fixtures

pytestmark = pytest.mark.pgreal

BOOK = PriceBook(
    version="pg-v1",
    source="test list",
    prices=(
        PricePoint(
            category=Category.MODEL_INPUT_TOKENS,
            unit="token",
            unit_price=Decimal("0.000002"),
            currency="USD",
            provider="anthropic",
        ),
    ),
)


def test_model_call_usage_and_estimates_persist_with_tenant_task_and_agent_attribution(
    stack: Stack,
) -> None:  # noqa: F811
    a, b = stack.member(), stack.member()
    agent = stack.agent(a)
    task = stack.task(a, agent, steps=({"model": {"model": "nano", "prompt": "p"}},))
    claimed = stack.claim(a, "w1")
    assert claimed is not None and claimed.id == task.id
    step = stack.tasks_repo.list_steps(principal_of(a), task.id)[0]
    priced = UsageService(stack.usage_repo, stack.tasks_repo, price_book=BOOK)
    priced.record_model_call(
        principal_of(a), claimed, "w1", step.id, 0, "anthropic", "claude-real", 1000, 250, "nano"
    )
    priced.record_model_call(
        principal_of(a), claimed, "w1", step.id, 0, "anthropic", "claude-real", 1000, 250, "nano"
    )  # a retry of the same call
    found = stack.usage_repo.list_records(principal_of(a), UsageFilter(task_id=task.id))
    model = [r for r in found if r.category.value.startswith("model_")]
    assert len(model) == 2  # idempotent: the repeat stored nothing
    inp = next(r for r in model if r.category is Category.MODEL_INPUT_TOKENS)
    assert (inp.provider, inp.resource_id, inp.quantity, inp.tenant_id, inp.agent_id) == (
        "anthropic",
        "claude-real",
        Decimal(1000),
        a.tenant,
        agent,
    )
    assert (
        inp.provenance["total_tokens"] == 1250
        and inp.provenance["alias"] == "nano"
        and inp.cost_amount is None
    )
    [estimate] = priced.estimates(
        principal_of(a), inp.id
    )  # exactly one, however often it was recorded
    assert (estimate.amount, estimate.currency, estimate.pricing_version, estimate.tenant_id) == (
        Decimal("0.002"),
        "USD",
        "pg-v1",
        a.tenant,
    )
    out = next(r for r in model if r.category is Category.MODEL_OUTPUT_TOKENS)
    assert (
        priced.estimates(principal_of(a), out.id) == []
    )  # the book has no output price: unknown, not zero
    summary = [
        s
        for s in priced.summary(principal_of(a), UsageFilter(task_id=task.id))
        if s.category is Category.MODEL_OUTPUT_TOKENS
    ]
    assert summary and summary[0].unpriced_records == 1
    # tenant isolation: B sees none of it, and the database holds it under A only
    assert stack.usage_repo.list_records(principal_of(b), UsageFilter(task_id=task.id)) == []
    assert {
        r[0]
        for r in rows(
            stack.cluster,
            "SELECT tenant_id FROM nexoro.usage_records WHERE task_id = %s",
            [task.id],
        )
    } == {a.tenant}
    assert rows(
        stack.cluster,
        "SELECT count(*) FROM nexoro.usage_estimates e JOIN nexoro.usage_records r ON r.id = e.usage_id WHERE r.task_id = %s",
        [task.id],
    ) == [(1,)]
