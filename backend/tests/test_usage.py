# ruff: noqa: E501
"""Usage and cost tracking (offline): what the runner and the tool executor genuinely measure,
idempotency, attribution, claim fencing, optional-failure handling, pricing and its provenance, and
the read API. In-memory stores; the SQL is reviewed in ``test_usage_sql.py``. No cost is ever
fabricated: a call that reports none stays unpriced."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from httpx import Response
from pydantic import ValidationError

from app.agents.models import AgentVersionCreate
from app.agents.service import AgentService
from app.connectors import gmail
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.execution.runner import TaskRunner
from app.memory.repository import StaleClaimError
from app.skills.errors import ConflictError
from app.tasks.models import DelegateCreate, TaskCreate, TaskStatus
from app.usage.models import Category, Measurement, PriceBook, PricePoint, UsageCreate, UsageFilter
from app.usage.repository import InMemoryRepository as InMemoryUsage
from app.usage.service import UsageService
from tests.rbac_support import TENANT_A, TENANT_B
from tests.test_connectors import OWNER, OWNER_B, VIEWER
from tests.test_task_runner import GET, HOOKS, SEARCH, Rig
from tests.test_tasks import OWNER as TASK_OWNER
from tests.test_tasks import Env as TaskEnv


class Harness:
    def __init__(self, repo: Any = None) -> None:
        HOOKS.clear()
        self.rig = Rig()
        e = self.rig.env
        self.repo = repo or InMemoryUsage(e.clock.now, claim_check=self._holds)
        self.usage = UsageService(self.repo, e.task_repo)
        self.rig.executor._usage = self.usage  # the executor reports every call it makes
        self.runner = TaskRunner(
            self.rig.tasks, self.rig.executor, self.rig.sandbox, usage=self.usage
        )
        self.agents = AgentService(e.agents)

    def _holds(self, principal: Any, fence: Any) -> bool:
        task = self.rig.env.task_repo.get_task(principal, fence.task_id)
        return (
            task is not None and task.status is TaskStatus.RUNNING and task.claimed_by == fence.worker
            and task.attempts == fence.attempt and task.claim_expires_at is not None
            and task.claim_expires_at > self.rig.env.clock.now()
        )  # fmt: skip

    def steps(self) -> list[dict[str, Any]]:
        return [
            self.rig.call(SEARCH, {"query": "is:unread"}),
            self.rig.call(GET, {"message_id": "m1"}),
        ]

    def task(self, steps: list[dict[str, Any]] | None = None, **kw: Any) -> Any:
        return self.rig.task(steps if steps is not None else self.steps(), **kw)

    def run(self, worker: str = "w1") -> Any:
        return self.runner.run_once(OWNER, worker)

    def records(self, **flt: Any) -> list[Any]:
        return self.usage.list_records(OWNER, UsageFilter(**flt))


@pytest.fixture
def h() -> Harness:
    return Harness()


def count(records: list[Any], category: Category) -> int:
    return sum(1 for r in records if r.category is category)


# ---------------------------------------------------------------------------- what is measured


def test_a_task_run_records_its_attempt_and_every_tool_call_attributed_to_the_pinned_agent_version(
    h: Harness,
) -> None:
    task = h.task()
    assert h.run().outcome == "completed"
    rows = h.records(task_id=task.id)
    assert count(rows, Category.TASK_EXECUTION) == 1 and count(rows, Category.TOOL_EXECUTION) == 2
    executions = {e.id for e in h.rig.env.repo._executions}
    for r in rows:
        assert (r.tenant_id, r.task_id, r.agent_id, r.agent_version) == (
            TENANT_A,
            task.id,
            h.rig.agent,
            1,
        )
        assert (
            r.measurement is Measurement.ACTUAL
            and r.cost_amount is None
            and r.currency is None
            and r.cost_basis is None
        )
    tools = [r for r in rows if r.category is Category.TOOL_EXECUTION]
    assert {r.resource_id for r in tools} == {SEARCH, GET} and {r.provider for r in tools} == {
        "gmail"
    }
    assert {r.execution_id for r in tools} == executions and all(
        r.unit == "call" and r.quantity == 1 and r.source == "tool_executor" for r in tools
    )
    assert all(r.provenance["status"] == "succeeded" for r in tools)
    [attempt] = [r for r in rows if r.category is Category.TASK_EXECUTION]
    assert (attempt.unit, attempt.source, attempt.idempotency_key) == (
        "attempt",
        "task_runner",
        f"task_attempt:{task.id}:1",
    )


def test_failed_calls_and_retries_are_counted_as_the_separate_consumption_they_are(
    h: Harness,
) -> None:
    url = f"{gmail.API}/messages/m1"
    good = h.rig.env.google.responses[url]
    task = h.task(max_attempts=3)
    h.rig.env.google.responses[url] = Response(503, text="down")
    assert h.run().outcome == "retrying"
    h.rig.env.google.responses[url] = good
    h.rig.env.clock.advance(seconds=60)
    assert h.run("w2").outcome == "completed"
    rows = h.records(task_id=task.id)
    assert count(rows, Category.TASK_EXECUTION) == 2  # attempts 1 and 2
    gets = [r for r in rows if r.resource_id == GET]
    assert (
        sorted(r.provenance["status"] for r in gets) == ["failed", "succeeded"]
        and len({r.execution_id for r in gets}) == 2
    )
    assert [r.provenance.get("error_code") for r in gets if r.provenance["status"] == "failed"] == [
        "provider_unavailable"
    ]
    assert count(rows, Category.TOOL_EXECUTION) == 3  # search once (not repeated), get twice
    assert len({r.idempotency_key for r in rows}) == len(rows)


def test_a_call_refused_before_the_provider_consumed_nothing_and_records_nothing(
    h: Harness,
) -> None:
    task = h.task(scope=[SEARCH])  # the second step needs a tool outside the declared scope
    assert h.run().outcome == "failed"
    rows = h.records(task_id=task.id)
    assert count(rows, Category.TOOL_EXECUTION) == 1
    assert (
        len(h.rig.env.repo._executions) == 2
    )  # the denied call is on the execution record, but not in usage


# ---------------------------------------------------------------------------- idempotency


def test_recording_the_same_event_again_is_a_no_op_and_a_reused_key_for_another_measurement_is_refused(
    h: Harness,
) -> None:
    h.task()
    h.run()
    execution = h.rig.env.repo._executions[0]
    first = h.usage.record_tool_execution(OWNER, execution, "gmail")
    assert first is not None and first[1] is False  # already recorded by the executor
    before = len(h.records())
    for _ in range(3):
        h.usage.record_tool_execution(OWNER, execution, "gmail")
    assert len(h.records()) == before
    key = first[0].idempotency_key
    with pytest.raises(ConflictError):
        h.usage.record(
            OWNER,
            UsageCreate(
                category=Category.TOOL_EXECUTION,
                resource_id=execution.tool_id,
                quantity=Decimal(5),
                unit="call",
                source="x",
                idempotency_key=key,
                task_id=execution.task_id,
                execution_id=execution.id,
            ),
        )


def test_the_same_tool_called_twice_is_two_records_and_the_same_attempt_twice_is_one(
    h: Harness,
) -> None:
    task = h.task([h.rig.call(SEARCH, {"query": "a"}), h.rig.call(SEARCH, {"query": "a"})])
    assert h.run().outcome == "completed"
    rows = h.records(task_id=task.id)
    assert count(rows, Category.TOOL_EXECUTION) == 2  # identical input, two genuine calls
    assert count(rows, Category.TASK_EXECUTION) == 1  # one claim, one attempt


# ---------------------------------------------------------------------------- costs and pricing


def test_a_provider_reported_charge_is_actual_and_everything_else_stays_unknown_not_zero(
    h: Harness,
) -> None:
    task = h.task()
    h.run()
    h.usage.record(
        OWNER,
        UsageCreate(
            category=Category.EXTERNAL_API,
            provider="acme",
            quantity=Decimal("3"),
            unit="request",
            source="acme_api",
            idempotency_key="acme:1",
            task_id=task.id,
            cost_amount=Decimal("0.0042"),
            currency="EUR",
        ),
    )
    rows = h.records(task_id=task.id)
    charged = [r for r in rows if r.cost_amount is not None]
    assert [(r.cost_amount, r.currency, r.cost_basis) for r in charged] == [
        (Decimal("0.0042"), "EUR", "actual")
    ]
    assert all(r.cost_amount is None and r.cost_basis is None for r in rows if r not in charged)
    summary = {
        (s.category, s.unit): s for s in h.usage.summary(OWNER, UsageFilter(task_id=task.id))
    }
    tools = summary[(Category.TOOL_EXECUTION, "call")]
    assert (tools.records, tools.unpriced_records, tools.costs) == (
        2,
        2,
        [],
    )  # unknown stays unknown
    api = summary[(Category.EXTERNAL_API, "request")]
    assert api.unpriced_records == 0 and [(c.basis, c.currency, c.amount) for c in api.costs] == [
        ("actual", "EUR", Decimal("0.0042"))
    ]
    with pytest.raises(ValidationError):
        UsageCreate(
            category=Category.EXTERNAL_API,
            quantity=Decimal(1),
            unit="request",
            source="s",
            idempotency_key="k",
            cost_amount=Decimal("1"),
        )  # a cost needs its currency
    with pytest.raises(ValidationError):
        UsageCreate(
            category=Category.EXTERNAL_API,
            quantity=Decimal(-1),
            unit="request",
            source="s",
            idempotency_key="k",
        )  # only a correction is negative


def test_estimates_need_a_known_price_use_exact_decimals_and_keep_their_currency(
    h: Harness,
) -> None:
    h.task()
    h.run()
    [call, *_] = [r for r in h.records() if r.category is Category.TOOL_EXECUTION]
    assert (
        h.usage.estimate(OWNER, call.id, PriceBook(version="v1", source="test")) is None
    )  # no price: no estimate
    assert (
        h.usage.estimate(
            OWNER,
            call.id,
            PriceBook(
                version="v1",
                source="test",
                prices=(
                    PricePoint(
                        category=Category.TASK_EXECUTION,
                        unit="attempt",
                        unit_price=Decimal("1"),
                        currency="USD",
                    ),
                ),
            ),
        )
        is None
    )
    api = h.usage.record(
        OWNER,
        UsageCreate(
            category=Category.EXTERNAL_API,
            provider="acme",
            quantity=Decimal("1234567"),
            unit="unit",
            source="acme_api",
            idempotency_key="acme:2",
        ),
    )[0]
    usd = PriceBook(
        version="rates-2026-01",
        source="contract A",
        prices=(
            PricePoint(
                category=Category.EXTERNAL_API,
                unit="unit",
                unit_price=Decimal("0.0000015"),
                currency="USD",
            ),
        ),
    )
    estimate = h.usage.estimate(OWNER, api.id, usd)
    assert (
        estimate is not None
        and estimate.amount == Decimal("1.8518505")
        and estimate.currency == "USD"
        and isinstance(estimate.amount, Decimal)
    )
    assert Decimal("0.1") * 3 == Decimal("0.3")  # decimal, not binary floating point
    eur = PriceBook(
        version="rates-2026-02",
        source="contract B",
        prices=(
            PricePoint(
                category=Category.EXTERNAL_API,
                unit="unit",
                unit_price=Decimal("0.0000012"),
                currency="EUR",
            ),
        ),
    )
    second = h.usage.estimate(OWNER, api.id, eur)
    assert second is not None and second.currency == "EUR" and second.amount == Decimal("1.4814804")
    first_again = h.usage.estimate(OWNER, api.id, usd)
    assert (
        first_again is not None
        and first_again.seq == estimate.seq
        and first_again.amount == estimate.amount
    )  # same version: the stored one


def test_pricing_provenance_is_kept_and_a_new_price_never_changes_history(h: Harness) -> None:
    api = h.usage.record(
        OWNER,
        UsageCreate(
            category=Category.EXTERNAL_API,
            provider="acme",
            quantity=Decimal(100),
            unit="unit",
            source="acme_api",
            idempotency_key="acme:3",
        ),
    )[0]
    v1 = PriceBook(
        version="v1",
        source="rate card 1",
        prices=(
            PricePoint(
                category=Category.EXTERNAL_API,
                unit="unit",
                unit_price=Decimal("0.01"),
                currency="USD",
            ),
        ),
    )
    v2 = PriceBook(
        version="v2",
        source="rate card 2",
        prices=(
            PricePoint(
                category=Category.EXTERNAL_API,
                unit="unit",
                unit_price=Decimal("0.02"),
                currency="USD",
            ),
        ),
    )
    old = h.usage.estimate(OWNER, api.id, v1)
    h.usage.estimate(OWNER, api.id, v2)
    history = h.usage.estimates(OWNER, api.id)
    assert [(e.pricing_version, e.pricing_source, e.amount) for e in history] == [
        ("v1", "rate card 1", Decimal("1.00")),
        ("v2", "rate card 2", Decimal("2.00")),
    ]
    assert old is not None and history[0] == old  # the v1 estimate is exactly what it was
    stored = h.repo._records[0]
    assert (
        stored.quantity == Decimal(100) and stored.cost_amount is None
    )  # the measurement is untouched
    [row] = h.usage.summary(OWNER, UsageFilter())
    assert [(c.basis, c.currency, c.amount) for c in row.costs] == [
        ("estimated", "USD", Decimal("2.00"))
    ] and row.unpriced_records == 0  # the newest price is what is summed; v1 remains on record
    other = PriceBook(
        version="v3",
        source="s",
        prices=(
            PricePoint(
                category=Category.EXTERNAL_API, unit="unit", unit_price=Decimal("1"), currency="USD"
            ),
        ),
    )
    charged = h.usage.record(
        OWNER,
        UsageCreate(
            category=Category.EXTERNAL_API,
            provider="acme",
            quantity=Decimal(1),
            unit="unit",
            source="acme_api",
            idempotency_key="acme:4",
            cost_amount=Decimal("5"),
            currency="USD",
        ),
    )[0]
    assert (
        h.usage.estimate(OWNER, charged.id, other) is None
    )  # a provider's charge is never replaced by an estimate


def test_amounts_in_different_currencies_are_never_added_or_converted(h: Harness) -> None:
    for i, (amount, currency) in enumerate(
        [("1.10", "EUR"), ("2.20", "EUR"), ("100", "INR"), ("3", "USD")]
    ):
        h.usage.record(
            OWNER,
            UsageCreate(
                category=Category.EXTERNAL_API,
                provider="acme",
                quantity=Decimal(1),
                unit="request",
                source="s",
                idempotency_key=f"c{i}",
                cost_amount=Decimal(amount),
                currency=currency,
            ),
        )
    [row] = h.usage.summary(OWNER, UsageFilter())
    assert (
        sorted((c.currency, c.amount) for c in row.costs)
        == [("EUR", Decimal("3.30")), ("INR", Decimal("100")), ("USD", Decimal("3"))]
        and row.quantity == 4
    )


# ---------------------------------------------------------------------------- attribution


def test_usage_cannot_be_attributed_to_another_tenant_task_or_agent(h: Harness) -> None:
    task = h.task()
    h.run()
    base = dict(category=Category.EXTERNAL_API, quantity=Decimal(1), unit="request", source="s")
    with pytest.raises(TenantNotFoundError):  # tenant B cannot reference tenant A's task
        h.usage.record(OWNER_B, UsageCreate(**base, idempotency_key="x1", task_id=task.id))
    with pytest.raises(ConflictError):  # nor name an agent the task does not run as
        h.usage.record(
            OWNER, UsageCreate(**base, idempotency_key="x2", task_id=task.id, agent_id=uuid4())
        )
    with pytest.raises(ConflictError):
        h.usage.record(
            OWNER,
            UsageCreate(
                **base, idempotency_key="x3", task_id=task.id, agent_id=h.rig.agent, agent_version=9
            ),
        )
    with pytest.raises(TenantNotFoundError):
        h.usage.record(OWNER, UsageCreate(**base, idempotency_key="x4", task_id=uuid4()))
    execution = h.rig.env.repo._executions[0]
    with pytest.raises(
        TenantNotFoundError
    ):  # an execution of tenant A cannot be recorded as tenant B's
        h.usage.record_tool_execution(OWNER_B, execution, "gmail")
    assert all(r.tenant_id == TENANT_A for r in h.repo._records)
    with pytest.raises(PermissionDeniedError):
        h.usage.record(VIEWER, UsageCreate(**base, idempotency_key="x5"))


def test_usage_is_tenant_isolated_for_listing_summaries_and_estimates(h: Harness) -> None:
    h.task()
    h.run()
    rec = h.records()[0]
    assert (
        h.usage.list_records(OWNER_B, UsageFilter()) == []
        and h.usage.summary(OWNER_B, UsageFilter()) == []
    )
    for call in (
        lambda: h.usage.estimate(OWNER_B, rec.id, PriceBook(version="v", source="s")),
        lambda: h.usage.estimates(OWNER_B, rec.id),
    ):
        with pytest.raises(TenantNotFoundError):
            call()
    for denied in (
        lambda: h.usage.list_records(VIEWER, UsageFilter()),
        lambda: h.usage.summary(VIEWER, UsageFilter()),
    ):
        with pytest.raises(PermissionDeniedError):
            denied()
    other = h.usage.record(
        OWNER_B,
        UsageCreate(
            category=Category.EXTERNAL_API,
            quantity=Decimal(1),
            unit="request",
            source="s",
            idempotency_key=rec.idempotency_key,
        ),
    )
    assert (
        other[1] is True and other[0].tenant_id == TENANT_B
    )  # the same key in another tenant is its own record


def test_delegated_child_usage_carries_the_childs_agent_version_and_its_provenance(
    h: Harness,
) -> None:
    e = h.rig.env
    a = h.rig.agent
    b = e.agent()
    h.agents.create_version(OWNER, b, AgentVersionCreate(instructions="specialist", publish=True))
    parent = h.rig.tasks.create(
        OWNER, TaskCreate(title="p", agent_id=a, steps=[{"title": "s", "input": {"x": 1}}])
    )
    claimed = h.rig.tasks.claim(OWNER, "w-parent")
    assert claimed is not None and claimed.id == parent.id
    h.usage.record_task_attempt(OWNER, claimed, "w-parent")
    child = h.rig.tasks.delegate(OWNER, parent.id, DelegateCreate(title="c", agent_id=b))
    got = h.rig.tasks.claim(OWNER, "w-child")
    assert got is not None and got.id == child.id
    h.usage.record_task_attempt(OWNER, got, "w-child")
    [p_rec] = h.records(task_id=parent.id)
    [c_rec] = h.records(task_id=child.id)
    assert (p_rec.agent_id, p_rec.agent_version) == (a, 1) and (
        c_rec.agent_id,
        c_rec.agent_version,
    ) == (b, 2)
    assert (
        c_rec.provenance["origin"] == "delegation"
        and c_rec.provenance["parent_task_id"] == str(parent.id)
        and c_rec.provenance["delegated_by_agent_id"] == str(a)
    )
    assert "parent_task_id" not in p_rec.provenance
    by_version = h.usage.summary(
        OWNER, UsageFilter(agent_id=b, agent_version=2), ("agent_id", "agent_version")
    )
    assert [(r.group, r.records) for r in by_version] == [
        ({"agent_id": str(b), "agent_version": "2"}, 1)
    ]
    assert h.records(agent_id=b, agent_version=1) == []


# ---------------------------------------------------------------------------- fencing and failures


def test_a_worker_that_lost_the_claim_cannot_record_an_attempt_and_the_new_attempt_is_unaffected(
    h: Harness,
) -> None:
    task = h.rig.tasks.create(OWNER, TaskCreate(title="t", agent_id=h.rig.agent, max_attempts=3))
    first = h.rig.tasks.claim(OWNER, "w1")
    assert first is not None and first.id == task.id
    h.rig.env.clock.advance(seconds=3600)  # the lease lapses and another worker takes over
    second = h.rig.tasks.claim(OWNER, "w2")
    assert second is not None and second.attempts == 2
    with pytest.raises(StaleClaimError):
        h.usage.record_task_attempt(OWNER, first, "w1")  # w1 no longer owns attempt 1
    with pytest.raises(StaleClaimError):
        h.usage.record_task_attempt(OWNER, second, "w1")  # nor can it write for the new attempt
    assert h.records(task_id=task.id) == []
    record, created = h.usage.record_task_attempt(OWNER, second, "w2")
    assert created and record.idempotency_key == f"task_attempt:{task.id}:2"
    assert h.usage.record_task_attempt(OWNER, second, "w2")[1] is False


def test_a_write_without_a_claim_checker_fails_closed() -> None:
    repo = InMemoryUsage()  # no checker
    from app.memory.repository import ClaimFence

    data = UsageCreate(
        category=Category.TASK_EXECUTION,
        quantity=Decimal(1),
        unit="attempt",
        source="task_runner",
        idempotency_key="k",
    )
    assert (
        repo.insert(OWNER, data, ClaimFence(task_id=uuid4(), worker="w", attempt=1)) is None
        and repo._records == []
    )


def test_failing_accounting_never_changes_how_the_task_or_the_tool_call_ends() -> None:
    class Down(InMemoryUsage):
        def insert(self, *args: Any, **kwargs: Any) -> Any:
            raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)

    h = Harness(Down())
    task = h.task()
    report = h.run()
    assert (
        report.outcome == "completed"
        and h.rig.tasks.get(OWNER, task.id).status is TaskStatus.COMPLETED
    )
    assert [s.status.value for s in h.rig.tasks.steps(OWNER, task.id)] == ["completed"] * 2
    assert len(h.rig.env.repo._executions) == 2  # the tool calls themselves were recorded as before


def test_a_runner_without_accounting_works_exactly_as_before() -> None:
    h = Harness()
    plain = TaskRunner(
        h.rig.tasks, h.rig.executor, h.rig.sandbox
    )  # the executor still reports tool calls
    h.task()
    assert plain.run_once(OWNER, "w1").outcome == "completed"
    assert (
        count(h.records(), Category.TASK_EXECUTION) == 0
        and count(h.records(), Category.TOOL_EXECUTION) == 2
    )


# ---------------------------------------------------------------------------- aggregation and API


def test_usage_can_be_filtered_and_grouped_by_task_agent_version_category_provider_and_time(
    h: Harness,
) -> None:
    t1, t2 = h.task(), h.task()
    h.run()
    h.run("w2")
    by_task = h.usage.summary(OWNER, UsageFilter(category=Category.TOOL_EXECUTION), ("task_id",))
    assert sorted(r.records for r in by_task) == [2, 2] and {
        r.group["task_id"] for r in by_task
    } == {str(t1.id), str(t2.id)}
    by_provider = h.usage.summary(OWNER, UsageFilter(), ("provider",))
    assert {(r.category, r.group["provider"], r.records) for r in by_provider} == {
        (Category.TOOL_EXECUTION, "gmail", 4),
        (Category.TASK_EXECUTION, None, 2),
    }
    now = h.rig.env.clock.now()
    assert len(h.records(since=now - timedelta(hours=1), until=now + timedelta(hours=1))) == 6
    assert (
        h.records(since=now + timedelta(hours=1)) == []
        and h.records(until=datetime(2000, 1, 1, tzinfo=UTC)) == []
    )
    assert h.records(provider="gmail", category=Category.TOOL_EXECUTION, limit=3).__len__() == 3
    with pytest.raises(ValueError):
        h.usage.summary(OWNER, UsageFilter(), ("tenant_id",))  # only the fixed groupings


def test_the_api_reads_records_and_summaries_with_the_usual_conventions() -> None:
    env = TaskEnv()
    repo = InMemoryUsage(env.clock.now, claim_check=lambda p, f: True)
    env.w.app.state.usage_repository = repo
    env.w.app.state.task_repository = env.repo
    usage = UsageService(repo, env.repo)
    agent = env.agent()
    task = env.task(agent_id=agent)
    claimed = env.svc.claim(TASK_OWNER, "w1")
    assert claimed is not None
    usage.record_task_attempt(TASK_OWNER, claimed, "w1")
    send = env.send
    rows = send("GET", TENANT_A, "/usage/records", "owner_a")
    assert rows.status_code == 200 and len(rows.json()) == 1
    body = rows.json()[0]
    assert (
        body["category"] == "task_execution"
        and body["agent_version"] == 1
        and body["cost_amount"] is None
        and body["task_id"] == str(task.id)
    )
    assert "tenant_id" not in body and "idempotency_key" not in body and "created_by" not in body
    assert (
        send(
            "GET",
            TENANT_A,
            f"/usage/records?task_id={task.id}&agent_id={agent}&agent_version=1&category=task_execution",
            "member_a",
        ).status_code
        == 200
    )
    summary = send(
        "GET", TENANT_A, "/usage/summary?group_by=agent_id&group_by=agent_version", "owner_a"
    ).json()
    assert (
        summary[0]["records"] == 1
        and summary[0]["unpriced_records"] == 1
        and summary[0]["costs"] == []
        and summary[0]["group"] == {"agent_id": str(agent), "agent_version": "1"}
    )
    assert (
        send("GET", TENANT_A, "/usage/records", "viewer_a").status_code == 403
        and send("GET", TENANT_A, "/usage/summary", "viewer_a").status_code == 403
    )
    assert send("GET", TENANT_A, "/usage/records", None).status_code == 401
    assert (
        send("GET", TENANT_B, "/usage/records", "viewer_a").json() == []
        and send("GET", TENANT_B, "/usage/summary", "viewer_a").json() == []
    )
    for bad in (
        "/usage/summary?group_by=tenant_id",
        "/usage/summary?group_by=provider&group_by=provider",
        "/usage/records?since=2026-01-01T00:00:00",
        "/usage/records?limit=0",
        "/usage/records?category=nope",
        "/usage/records?agent_version=0",
    ):
        assert send("GET", TENANT_A, bad, "owner_a").status_code == 422, bad
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        assert (
            send(method, TENANT_A, "/usage/records", "owner_a", {}).status_code == 405
        )  # usage is written by the system only
    env.w.app.state.usage_repository = None
    assert send("GET", TENANT_A, "/usage/records", "owner_a").status_code == 503


def test_an_execution_without_a_task_still_cannot_be_recorded_for_another_tenant(
    h: Harness,
) -> None:
    h.task()
    h.run()
    direct = h.rig.env.repo._executions[0].model_copy(
        update={"task_id": None, "id": uuid4()}
    )  # a call made outside any task
    with pytest.raises(TenantNotFoundError):
        h.usage.record_tool_execution(OWNER_B, direct, "gmail")
    mine = h.usage.record_tool_execution(OWNER, direct, "gmail")
    assert (
        mine is not None
        and mine[0].task_id is None
        and mine[0].agent_id == direct.agent_id
        and mine[0].agent_version is None
    )
    assert all(r.tenant_id == TENANT_A for r in h.repo._records)
