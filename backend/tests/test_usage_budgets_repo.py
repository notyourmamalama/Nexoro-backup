# ruff: noqa: E501
"""Token budget reservations: the models, the in-memory repository, and the reviewed migration SQL
``bg1_0001`` (offline). The PostgreSQL behaviour is proved in ``test_pg_budgets.py`` (real server)."""

import threading
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from app.core.security.contracts import TenantPrincipal, TenantRole, TenantScope
from app.db.migrate import HEAD, REVISIONS
from app.memory.repository import ClaimFence, StaleClaimError
from app.usage import budget_sql
from app.usage.budgets import (
    BudgetLimit,
    BudgetScope,
    ReservationRequest,
    ReservationStatus,
)
from app.usage.models import Category, UsageCreate
from app.usage.repository import InMemoryRepository

T1, T2 = uuid4(), uuid4()
A1, A2 = uuid4(), uuid4()
TASK, STEP = uuid4(), uuid4()


def who(tenant: UUID) -> TenantPrincipal:
    return TenantPrincipal(user_id=uuid4(), tenant=TenantScope(tenant, TenantRole.OWNER))


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 11, 19, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def req(key: str, tokens: int, agent: UUID = A1, **kw: Any) -> ReservationRequest:
    return ReservationRequest(
        key=key, task_id=TASK, agent_id=agent, step_id=STEP, attempt=1, turn=0, tokens=tokens, **kw
    )


def spend(repo: InMemoryRepository, tenant: UUID, agent: UUID, tokens: int, key: str) -> None:
    repo.insert(
        who(tenant),
        UsageCreate(
            category=Category.MODEL_INPUT_TOKENS, quantity=Decimal(tokens), unit="token",
            source="task_runner", idempotency_key=key, agent_id=agent,
        ),
        None,
    )  # fmt: skip


@pytest.fixture
def repo() -> InMemoryRepository:
    return InMemoryRepository(Clock())


# ------------------------------------------------------------------ models


@pytest.mark.parametrize(
    "bad",
    [
        {"key": "has space"},
        {"key": ""},
        {"key": "k" * 201},
        {"tokens": 0},
        {"tokens": 10**9 + 1},
        {"attempt": 0},
        {"turn": -1},
        {"ttl_seconds": 0},
        {"ttl_seconds": 3601},
        {"platform_limit": 0},
        {"unknown": 1},
    ],
)
def test_a_reservation_request_is_strict(bad: dict[str, Any]) -> None:
    fields: dict[str, Any] = {
        "key": "k", "task_id": TASK, "agent_id": A1, "step_id": STEP, "attempt": 1, "turn": 0,
        "tokens": 1,
    } | bad  # fmt: skip
    with pytest.raises(ValidationError):
        ReservationRequest(**fields)


def test_a_stored_limit_is_a_tenant_limit_or_an_agent_limit_with_its_agent() -> None:
    assert BudgetLimit(scope=BudgetScope.TENANT, token_limit=5).agent_id is None
    assert BudgetLimit(scope=BudgetScope.AGENT, agent_id=A1, token_limit=5).agent_id == A1
    for bad in (
        {"scope": BudgetScope.TENANT, "agent_id": A1, "token_limit": 5},
        {"scope": BudgetScope.AGENT, "token_limit": 5},
        {"scope": BudgetScope.PLATFORM, "token_limit": 5},
        {"scope": BudgetScope.EXECUTION, "token_limit": 5},
        {"scope": BudgetScope.TENANT, "token_limit": 0},
        {"scope": BudgetScope.TENANT, "token_limit": 10**12 + 1},
    ):
        with pytest.raises(ValidationError):
            BudgetLimit(**bad)


# ------------------------------------------------------------------ in-memory repository


def test_without_any_budget_nothing_is_reserved_or_written(repo: InMemoryRepository) -> None:
    result = repo.reserve(who(T1), req("k", 100))
    assert result.budgeted is False and result.reservation is None and result.denied is None
    assert repo._reservations == {}
    repo.set_budget(who(T1), BudgetScope.TENANT, None, 10)
    repo.set_budget(who(T1), BudgetScope.TENANT, None, None)  # removed again
    assert repo.reserve(who(T1), req("k", 100)).budgeted is False


def test_set_budget_validates_and_lists_per_tenant(repo: InMemoryRepository) -> None:
    p1 = who(T1)
    for scope, agent, limit in (
        (BudgetScope.TENANT, A1, 5),
        (BudgetScope.AGENT, None, 5),
        (BudgetScope.PLATFORM, None, 5),
        (BudgetScope.EXECUTION, None, 5),
        (BudgetScope.TENANT, None, 0),
        (BudgetScope.TENANT, None, 10**12 + 1),
        (BudgetScope.AGENT, None, None),
    ):
        with pytest.raises(ValueError):
            repo.set_budget(p1, scope, agent, limit)
    repo.set_budget(p1, BudgetScope.TENANT, None, 100)
    repo.set_budget(p1, BudgetScope.TENANT, None, 200)  # replaced, never duplicated
    repo.set_budget(p1, BudgetScope.AGENT, A1, 50)
    assert [(b.scope, b.agent_id, b.token_limit) for b in repo.list_budgets(p1)] == [
        (BudgetScope.AGENT, A1, 50),
        (BudgetScope.TENANT, None, 200),
    ]
    assert repo.list_budgets(who(T2)) == []


def test_a_grant_needs_room_in_every_scope_and_the_first_blocking_scope_is_named(
    repo: InMemoryRepository,
) -> None:
    p = who(T1)
    repo.set_budget(p, BudgetScope.TENANT, None, 100)
    repo.set_budget(p, BudgetScope.AGENT, A1, 60)
    first = repo.reserve(p, req("a", 50))
    assert first.reservation is not None and first.reservation.status is ReservationStatus.RESERVED
    assert not first.reservation.platform and first.budgeted
    over_agent = repo.reserve(p, req("b", 20))  # agent 60: 50 held + 20; the tenant would allow it
    assert over_agent.reservation is None and over_agent.denied is not None
    d = over_agent.denied
    assert (d.scope, d.limit, d.used, d.reserved, d.remaining, d.requested) == (
        BudgetScope.AGENT, 60, 0, 50, 10, 20,
    )  # fmt: skip
    assert d.resumable is False and d.resets_at is None
    assert (
        repo.reserve(p, req("c", 50, agent=A2)).reservation is not None
    )  # other agent: tenant has 50 left
    blocked = repo.reserve(p, req("d", 1, agent=A2))
    assert blocked.denied is not None and blocked.denied.scope is BudgetScope.TENANT
    assert blocked.denied.remaining == 0
    assert len(repo._reservations) == 2  # a denial writes nothing


def test_used_tokens_come_from_the_ledger_per_tenant_and_agent(repo: InMemoryRepository) -> None:
    p = who(T1)
    repo.set_budget(p, BudgetScope.TENANT, None, 100)
    repo.set_budget(p, BudgetScope.AGENT, A1, 60)
    spend(repo, T1, A1, 40, "u1")
    spend(repo, T1, A2, 55, "u2")  # counts for the tenant, not for A1
    spend(repo, T2, A1, 999, "u3")  # another tenant: never counted
    assert repo.reserve(p, req("x", 10, agent=A2)).denied is not None  # tenant: 95 + 10 > 100
    ok = repo.reserve(p, req("y", 5, agent=A2))  # tenant: 95 + 5 == 100
    assert ok.reservation is not None
    d = repo.reserve(p, req("z", 21)).denied  # A1 used 40 + 21 > 60
    assert d is not None and (d.scope, d.used, d.remaining) == (BudgetScope.AGENT, 40, 20)
    # the ledger, not the reservation, is the truth once usage is recorded: output tokens count too
    repo.insert(
        p,
        UsageCreate(
            category=Category.MODEL_OUTPUT_TOKENS, quantity=Decimal(20), unit="token",
            source="task_runner", idempotency_key="u4", agent_id=A1,
        ),
        None,
    )  # fmt: skip
    assert repo.reserve(p, req("w", 1)).denied is not None  # A1 used 60 of 60
    repo.insert(  # a tool execution is not a token: never counted
        who(T1),
        UsageCreate(
            category=Category.TOOL_EXECUTION, quantity=Decimal(1000), unit="call",
            source="tool_executor", idempotency_key="u5", agent_id=A2,
        ),
        None,
    )  # fmt: skip
    assert repo.reserve(who(T1), req("v", 0 + 1, agent=A2)).denied is not None  # tenant is full


def test_the_platform_limit_is_one_aggregate_across_tenants(repo: InMemoryRepository) -> None:
    a = repo.reserve(who(T1), req("p1", 60, platform_limit=100))
    assert a.reservation is not None and a.reservation.platform
    b = repo.reserve(who(T2), req("p1", 50, platform_limit=100))  # same key, other tenant
    d = b.denied
    assert d is not None and (d.scope, d.limit, d.used, d.reserved, d.remaining) == (
        BudgetScope.PLATFORM, 100, 0, 60, 40,
    )  # fmt: skip
    assert repo.reserve(who(T2), req("p2", 40, platform_limit=100)).reservation is not None
    assert (
        repo.reserve(who(T2), req("p3", 1)).budgeted is False
    )  # no platform_limit passed, no budget
    repo.commit(who(T1), "p1", 10)  # 60 held becomes 10 used
    assert repo._platform == [40, 10]
    assert repo.reserve(who(T1), req("p4", 51, platform_limit=100)).denied is not None
    assert repo.reserve(who(T1), req("p5", 50, platform_limit=100)).reservation is not None


def test_agent_is_checked_before_tenant_before_platform(repo: InMemoryRepository) -> None:
    p = who(T1)
    repo.set_budget(p, BudgetScope.TENANT, None, 5)
    repo.set_budget(p, BudgetScope.AGENT, A1, 5)
    assert repo.reserve(p, req("a", 10, platform_limit=5)).denied.scope is BudgetScope.AGENT  # type: ignore[union-attr]
    repo.set_budget(p, BudgetScope.AGENT, A1, None)
    assert repo.reserve(p, req("b", 10, platform_limit=5)).denied.scope is BudgetScope.TENANT  # type: ignore[union-attr]
    repo.set_budget(p, BudgetScope.TENANT, None, None)
    assert repo.reserve(p, req("c", 10, platform_limit=5)).denied.scope is BudgetScope.PLATFORM  # type: ignore[union-attr]
    assert repo._platform == [0, 0] and repo._reservations == {}  # nothing held by any denial


def test_a_repeated_key_replays_whatever_its_status(repo: InMemoryRepository) -> None:
    p = who(T1)
    repo.set_budget(p, BudgetScope.TENANT, None, 10)
    first = repo.reserve(p, req("k", 10))
    again = repo.reserve(p, req("k", 10))  # no room for a second one, yet it replays
    assert again.replayed and again.reservation == first.reservation and again.denied is None
    repo.release(p, "k")
    after = repo.reserve(p, req("k", 10))
    assert after.replayed and after.reservation is not None
    assert after.reservation.status is ReservationStatus.RELEASED
    assert repo.reserve(who(T2), req("k", 10, platform_limit=20)).replayed is False  # per tenant


def test_commit_and_release_settle_once_and_are_idempotent(repo: InMemoryRepository) -> None:
    p = who(T1)
    repo.set_budget(p, BudgetScope.TENANT, None, 100)
    repo.reserve(p, req("c", 30, platform_limit=100))
    repo.reserve(p, req("r", 30, platform_limit=100))
    assert repo._platform == [60, 0]
    committed = repo.commit(p, "c", 12)
    assert committed is not None and committed.status is ReservationStatus.COMMITTED
    assert committed.actual_tokens == 12 and committed.settled_at is not None
    assert repo.commit(p, "c", 99) == committed  # unchanged, counters untouched
    assert repo.release(p, "c") == committed  # a committed row cannot be released
    released = repo.release(p, "r", "provider_failed")
    assert released is not None and released.status is ReservationStatus.RELEASED
    assert released.release_reason == "provider_failed" and released.actual_tokens is None
    assert repo.commit(p, "r", 5) == released  # recovered/released: unchanged
    assert repo.release(p, "r", "again") == released
    assert repo._platform == [0, 12]
    assert repo.commit(p, "unknown", 1) is None and repo.release(p, "unknown") is None
    assert repo.commit(who(T2), "c", 1) is None  # another tenant's key is unknown
    assert repo.release(who(T2), "r") is None
    with pytest.raises(ValueError):
        repo.commit(p, "c", -1)
    with pytest.raises(ValueError):
        repo.release(p, "c", "")


def test_the_platform_counter_never_goes_below_zero(repo: InMemoryRepository) -> None:
    repo.reserve(who(T1), req("a", 5, platform_limit=100))
    repo._platform[0] = 2  # drift: the counter is lower than the row
    repo.release(who(T1), "a")
    assert repo._platform[0] == 0


def test_expired_reservations_stop_counting_and_recovery_releases_them(
    repo: InMemoryRepository,
) -> None:
    clock = repo._clock
    assert isinstance(clock, Clock)
    p = who(T1)
    repo.set_budget(p, BudgetScope.TENANT, None, 10)
    repo.reserve(p, req("old", 10, platform_limit=100, ttl_seconds=60))
    repo.reserve(who(T2), req("other", 5, platform_limit=100, ttl_seconds=60))
    assert repo.reserve(p, req("blocked", 1)).denied is not None
    clock.now += timedelta(seconds=61)
    granted = repo.reserve(
        p, req("fresh", 10)
    )  # the expired hold no longer counts, even unrecovered
    assert granted.reservation is not None
    assert repo.recover_abandoned(p) == 1  # only THIS tenant's, only the expired
    assert repo._platform == [5, 0]  # T2's hold stays; T1's platform hold was returned
    old = repo.commit(p, "old", 4)  # recovered while the call ran: the spend still counts
    assert old is not None and old.status is ReservationStatus.COMMITTED and old.actual_tokens == 4
    assert repo._platform == [5, 4]  # used moves, reserved is not given back a second time
    assert repo.commit(p, "old", 9) == old and repo._platform == [5, 4]  # idempotent
    assert repo.recover_abandoned(p) == 0
    assert repo.recover_abandoned(who(T2)) == 1 and repo._platform == [0, 4]


def test_a_stale_fence_raises_and_writes_nothing(repo: InMemoryRepository) -> None:
    fence = ClaimFence(task_id=TASK, worker="w1", attempt=1)
    repo.set_budget(who(T1), BudgetScope.TENANT, None, 10)
    with pytest.raises(StaleClaimError):  # no checker: fails closed
        repo.reserve(who(T1), req("k", 1), fence)
    live = InMemoryRepository(Clock(), claim_check=lambda _p, f: f.worker == "w1")
    live.set_budget(who(T1), BudgetScope.TENANT, None, 10)
    assert live.reserve(who(T1), req("k", 1), fence).reservation is not None
    with pytest.raises(StaleClaimError):
        live.reserve(who(T1), req("k2", 1), ClaimFence(task_id=TASK, worker="w2", attempt=1))
    assert len(live._reservations) == 1


def test_concurrent_reserves_never_exceed_the_limit(repo: InMemoryRepository) -> None:
    p = who(T1)
    repo.set_budget(p, BudgetScope.TENANT, None, 50)
    granted: list[bool] = []
    start = threading.Barrier(20)

    def go(i: int) -> None:
        start.wait()
        granted.append(
            repo.reserve(p, req(f"k{i}", 10, agent=(A1, A2)[i % 2])).reservation is not None
        )

    pool = [threading.Thread(target=go, args=(i,)) for i in range(20)]
    for t in pool:
        t.start()
    for t in pool:
        t.join()
    assert sum(granted) == 5


# ------------------------------------------------------------------ migration SQL text


UP = "\n".join(s.sql for s in budget_sql.upgrade_statements())
DOWN = "\n".join(s.sql for s in budget_sql.downgrade_statements())


@pytest.mark.registry
def test_the_revision_follows_the_current_head_and_is_the_new_head() -> None:
    ids = [r.id for r in REVISIONS]
    assert budget_sql.REVISION == "bg1_0001"
    assert budget_sql.DOWN_REVISION == "cv1_0001"
    assert ids.index("bg1_0001") == ids.index("cv1_0001") + 1  # it follows cv1 directly
    assert HEAD == ids[-1]  # later migrations follow it; the head is whatever the chain ends on


def test_the_budget_tables_are_tenant_scoped_forced_rls_with_exact_grants() -> None:
    for table in (budget_sql.BUDGETS, budget_sql.RESERVATIONS):
        assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY" in UP
        assert f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY" in UP
    assert UP.count("tenant_id = (SELECT nexoro_sec.current_tenant_id())") >= 7
    assert "FOREIGN KEY (agent_id, tenant_id) REFERENCES nexoro.agents (id, tenant_id)" in UP
    assert "FOREIGN KEY (task_id, tenant_id) REFERENCES nexoro.tasks (id, tenant_id)" in UP
    assert "UNIQUE (tenant_id, idempotency_key)" in UP
    assert (
        "token_budgets_tenant_key ON nexoro.token_budgets (tenant_id) WHERE scope = 'tenant'" in UP
    )
    assert "(tenant_id, agent_id) WHERE scope = 'agent'" in UP
    # budgets: the app changes only the limit; reservations: only the settlement, never deleted
    assert budget_sql.BUDGET_UPDATE == ("token_limit", "updated_at")
    assert budget_sql.RESERVATION_UPDATE == (
        "actual_tokens",
        "status",
        "settled_at",
        "release_reason",
    )
    for column in ("status", "actual_tokens", "created_at", "settled_at", "release_reason"):
        assert column not in budget_sql.RESERVATION_INSERT
    assert "GRANT DELETE ON TABLE nexoro.token_budgets TO nexoro_app" in UP
    assert "GRANT DELETE ON TABLE nexoro.token_reservations" not in UP
    assert sum("privileges as intended" in s.label for s in budget_sql.upgrade_statements()) == 3


def test_the_platform_counters_are_aggregate_only_and_not_tenant_scoped() -> None:
    table = budget_sql.COUNTERS
    block = UP[UP.index(f"CREATE TABLE {table}") :].split(")\n", 1)[0] + ")"
    assert "tenant_id" not in block and "CHECK (id)" in block and "DEFAULT true" in block
    assert "reserved_tokens bigint NOT NULL DEFAULT 0" in block and "used_tokens bigint" in block
    assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY" not in UP
    assert f"GRANT INSERT (reserved_tokens, used_tokens) ON TABLE {table} TO nexoro_app" in UP
    assert f"GRANT UPDATE (reserved_tokens, used_tokens) ON TABLE {table} TO nexoro_app" in UP
    assert f"GRANT DELETE ON TABLE {table}" not in UP
    assert budget_sql.COUNTER_COLUMNS == ("reserved_tokens", "used_tokens")


def test_one_index_serves_the_usage_sums() -> None:
    assert (
        "usage_budget_idx ON nexoro.usage_records (tenant_id, category, agent_id) INCLUDE (quantity)"
        in UP
    )
    assert "DROP INDEX nexoro.usage_budget_idx" in DOWN


def test_the_downgrade_refuses_while_budgets_reservations_or_counters_exist() -> None:
    assert "bg1 downgrade refused" in DOWN
    for needle in (
        "EXISTS (SELECT 1 FROM nexoro.token_budgets)",
        "EXISTS (SELECT 1 FROM nexoro.token_reservations)",
        "reserved_tokens <> 0 OR used_tokens <> 0",
        "ALTER TABLE nexoro.token_budgets NO FORCE ROW LEVEL SECURITY",
    ):
        assert needle in DOWN
    assert DOWN.index("bg1 downgrade refused") < DOWN.index("DROP TABLE nexoro.token_reservations")
    assert DOWN.index("DROP TABLE nexoro.token_reservations") < DOWN.index(
        "DROP TABLE nexoro.token_budgets"
    )


def test_no_migration_statement_carries_a_percent_or_backslash() -> None:
    for statement in (*budget_sql.upgrade_statements(), *budget_sql.downgrade_statements()):
        assert "%" not in statement.sql and "\\" not in statement.sql, statement.label


def test_a_row_released_explicitly_stays_released_on_a_late_commit(
    repo: InMemoryRepository,
) -> None:
    p = who(T1)
    repo.reserve(p, req("r", 5, platform_limit=100))
    released = repo.release(p, "r", "provider_failed")
    assert repo.commit(p, "r", 3) == released and repo._platform == [0, 0]
