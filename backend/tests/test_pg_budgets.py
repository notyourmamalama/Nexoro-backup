# ruff: noqa: E501, F811, S608
"""Hierarchical token budgets and atomic reservations in a REAL PostgreSQL (marker pgreal): the
migration's objects, forced RLS and exact grants, real concurrent reservations that never exceed a
tenant, agent or platform limit, idempotency, settlement, abandoned-reservation recovery, platform
counter consistency, tenant isolation and a production worker denied by a tenant budget."""

import json
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from app.agents.models import AgentCreate
from app.db.migrate import HEAD, rollback_statements
from app.memory.repository import ClaimFence, StaleClaimError
from app.usage.budgets import (
    BudgetScope,
    ReservationRequest,
    ReservationStatus,
    ReserveResult,
)
from app.usage.models import Category, UsageCreate
from tests.pg_support import Cluster, Member, principal_of, rows, scalar
from tests.test_pg_integration import (  # noqa: F401 - the shared fixtures
    DbError,
    Stack,
    _scripted,
    _worker_env,
    expect_sqlstate,
    fresh_cluster,
    pg_cluster,
    stack,
    threads,
)

pytestmark = pytest.mark.pgreal

STEP = {"model": {"model": "nano", "prompt": "p", "max_tokens": 50}}


@dataclass
class Tenant:
    who: Member
    agents: list[UUID]
    task_id: UUID
    step_id: UUID

    @property
    def p(self) -> Any:
        return principal_of(self.who)


def tenant(stack: Stack, agents: int = 1) -> Tenant:
    who = stack.member()
    ids = [
        stack.agents.create(principal_of(who), AgentCreate(name=f"a{i}", instructions="work")).id
        for i in range(agents)
    ]
    task = stack.task(who, ids[0], steps=(STEP,))
    step = stack.tasks_repo.list_steps(principal_of(who), task.id)[0]
    return Tenant(who, ids, task.id, step.id)


def rq(
    t: Tenant,
    key: str,
    tokens: int,
    agent: int = 0,
    platform_limit: int | None = None,
    ttl: int = 300,
) -> ReservationRequest:
    return ReservationRequest(
        key=key,
        task_id=t.task_id,
        agent_id=t.agents[agent],
        step_id=t.step_id,
        attempt=1,
        turn=0,
        tokens=tokens,
        platform_limit=platform_limit,
        ttl_seconds=ttl,
    )


def reserve(
    stack: Stack,
    t: Tenant,
    key: str,
    tokens: int,
    agent: int = 0,
    platform_limit: int | None = None,
    ttl: int = 300,
) -> ReserveResult:
    return stack.usage.reserve_tokens(t.p, rq(t, key, tokens, agent, platform_limit, ttl))


def set_limits(stack: Stack, t: Tenant, tenant_limit: int | None = None, **agents: int) -> None:
    if tenant_limit is not None:
        stack.usage.set_token_budget(t.p, BudgetScope.TENANT, None, tenant_limit)
    for index, limit in agents.items():
        stack.usage.set_token_budget(t.p, BudgetScope.AGENT, t.agents[int(index[1:])], limit)


def db_rows(stack: Stack, t: Tenant, columns: str = "status") -> list[tuple[Any, ...]]:
    return rows(
        stack.cluster,
        f"SELECT {columns} FROM nexoro.token_reservations WHERE tenant_id = %s ORDER BY created_at, idempotency_key",
        [t.who.tenant],
    )


def held(stack: Stack, t: Tenant) -> int:
    """Tokens currently held (status reserved) by this tenant, straight from the table."""
    return int(
        scalar(
            stack.cluster,
            "SELECT coalesce(sum(tokens), 0) FROM nexoro.token_reservations WHERE tenant_id = %s AND status = 'reserved'",
            [t.who.tenant],
        )
    )


def counters(stack: Stack) -> tuple[int, int]:
    found = rows(stack.cluster, "SELECT reserved_tokens, used_tokens FROM nexoro.platform_counters")
    return (int(found[0][0]), int(found[0][1])) if found else (0, 0)


def spend(stack: Stack, t: Tenant, input_tokens: int, output_tokens: int = 0) -> None:
    """Model tokens in the usage ledger, through the real fenced path (claims the tenant's task)."""
    claimed = stack.claim(t.who, f"w-{uuid4()}")
    assert claimed is not None
    stack.usage.record_model_call(
        t.p, claimed, claimed.claimed_by or "", t.step_id, 0, "anthropic", "m", input_tokens, output_tokens, "nano"
    )  # fmt: skip


# ---------------------------------------------------------------------------- the migration


@pytest.mark.registry
def test_the_budget_tables_have_forced_rls_exact_grants_policies_and_indexes(
    pg_cluster: Cluster,
) -> None:
    c = pg_cluster
    for table in ("token_budgets", "token_reservations"):
        assert rows(
            c,
            "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid = %s::regclass",
            [f"nexoro.{table}"],
        ) == [(True, True)], table
        # bg2_0001: the owner-run platform functions have their own policies, on platform rows only (the staff functions' `adN_` policies are pinned by the catalog golden)
        assert rows(
            c,
            "SELECT policyname, qual, with_check FROM pg_policies WHERE schemaname = 'nexoro' AND tablename = %s AND NOT ('nexoro_app' = ANY(roles)) AND policyname !~ '^ad[0-9]+_' ORDER BY policyname",
            [table],
        ) == (
            [
                ("bg2_platform_insert", None, "platform"),
                ("bg2_platform_select", "platform", None),
                ("bg2_platform_update", "platform", "platform"),
            ]
            if table == "token_reservations"
            else []
        ), table
        assert (
            scalar(c, "SELECT count(*) FROM pg_policies WHERE tablename = %s", [table]) >= 3
        )  # select/insert/update at least
    # platform_counters holds two aggregate numbers and no tenant data: deliberately not tenant scoped
    assert rows(
        c,
        "SELECT relrowsecurity FROM pg_class WHERE oid = 'nexoro.platform_counters'::regclass",
    ) == [(False,)]
    assert {
        r[0]
        for r in rows(
            c,
            "SELECT attname FROM pg_attribute WHERE attrelid = 'nexoro.platform_counters'::regclass AND attnum > 0 AND NOT attisdropped",
        )
    } == {"id", "reserved_tokens", "used_tokens"}
    expected = {  # table: (delete allowed, update columns exactly)
        "token_budgets": (True, {"token_limit", "updated_at"}),
        "token_reservations": (False, {"actual_tokens", "status", "settled_at", "release_reason"}),
    }
    for table, (delete, update_columns) in expected.items():
        qualified = f"nexoro.{table}"
        for privilege in ("TRUNCATE", "REFERENCES", "TRIGGER"):
            assert (
                scalar(
                    c, "SELECT has_table_privilege('nexoro_app', %s, %s)", [qualified, privilege]
                )
                is False
            ), (table, privilege)
        assert (
            scalar(c, "SELECT has_table_privilege('nexoro_app', %s, 'DELETE')", [qualified])
            is delete
        ), table
        assert (
            scalar(c, "SELECT has_table_privilege('nexoro_app', %s, 'SELECT')", [qualified]) is True
        )
        for role in ("anon", "authenticated", "service_role"):
            for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                assert (
                    scalar(
                        c, "SELECT has_table_privilege(%s, %s, %s)", [role, qualified, privilege]
                    )
                    is False
                ), (table, role, privilege)
        update = {
            r[0]
            for r in rows(
                c,
                "SELECT attname FROM pg_attribute WHERE attrelid = %s::regclass AND attnum > 0 AND NOT attisdropped AND has_column_privilege('nexoro_app', attrelid, attnum, 'UPDATE')",
                [qualified],
            )
        }
        assert update == update_columns, (table, update ^ update_columns)
    insert = {
        t: {
            r[0]
            for r in rows(
                c,
                "SELECT attname FROM pg_attribute WHERE attrelid = %s::regclass AND attnum > 0 AND NOT attisdropped AND has_column_privilege('nexoro_app', attrelid, attnum, 'INSERT')",
                [f"nexoro.{t}"],
            )
        }
        for t in expected
    }
    assert {"tenant_id", "scope", "agent_id", "token_limit"} <= insert["token_budgets"]
    assert {
        "id",
        "tenant_id",
        "idempotency_key",
        "task_id",
        "agent_id",
        "tokens",
        "expires_at",
    } <= (insert["token_reservations"])
    for settled in ("actual_tokens", "status", "settled_at", "release_reason"):
        assert settled not in insert["token_reservations"], settled  # born reserved, never settled
    # bg2_0001: the application role holds NOTHING on the counters (any privilege, any column)
    assert (
        scalar(
            c,
            "SELECT has_table_privilege('nexoro_app', 'nexoro.platform_counters', 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER') "
            "OR has_any_column_privilege('nexoro_app', 'nexoro.platform_counters', 'SELECT, INSERT, UPDATE, REFERENCES')",
        )
        is False
    )
    assert (
        scalar(
            c,
            "SELECT count(*) FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) a WHERE c.oid = 'nexoro.platform_counters'::regclass AND a.grantee <> c.relowner",
        )
        == 0
    )
    indexes = [
        r[0]
        for r in rows(
            c,
            "SELECT indexdef FROM pg_indexes WHERE schemaname = 'nexoro' AND tablename = 'token_reservations'",
        )
    ]
    assert any("(tenant_id, status, expires_at)" in d for d in indexes), indexes
    assert any("(tenant_id, agent_id, status)" in d for d in indexes), indexes
    assert any("UNIQUE" in d and "(tenant_id, idempotency_key)" in d for d in indexes), (
        indexes
    )  # the idempotency key
    ledger = [
        r[0]
        for r in rows(
            c,
            "SELECT indexdef FROM pg_indexes WHERE schemaname = 'nexoro' AND tablename = 'usage_records'",
        )
    ]
    assert any("tenant_id" in d and "category" in d and "agent_id" in d for d in ledger), (
        ledger
    )  # serves the used-token sums


def test_the_database_refuses_malformed_budget_reservation_and_counter_rows(stack: Stack) -> None:
    t = tenant(stack, 2)
    other = tenant(stack)
    c = stack.cluster
    budget = "INSERT INTO nexoro.token_budgets (tenant_id, scope, agent_id, token_limit, created_by) VALUES (%s, %s, %s, %s, %s)"
    user = t.who.user
    for scope, agent, limit, state in (
        ("tenant", None, 0, "23514"),  # a limit is positive
        ("tenant", None, 10**12 + 1, "23514"),
        ("platform", None, 5, "23514"),  # only tenant and agent rows exist
        ("agent", None, 5, "23514"),  # an agent limit names its agent
        ("tenant", t.agents[0], 5, "23514"),  # a tenant limit names none
        ("agent", other.agents[0], 5, "23503"),  # another tenant's agent: the composite FK
    ):
        expect_sqlstate(c, state, budget, [t.who.tenant, scope, agent, limit, user])
    with c.admin() as conn:
        conn.execute(budget.encode(), [t.who.tenant, "tenant", None, 5, user])
        conn.execute(budget.encode(), [t.who.tenant, "agent", t.agents[0], 5, user])
    expect_sqlstate(c, "23505", budget, [t.who.tenant, "tenant", None, 6, user])  # one per tenant
    expect_sqlstate(c, "23505", budget, [t.who.tenant, "agent", t.agents[0], 6, user])  # per agent
    with c.admin() as conn:
        conn.execute(
            budget.encode(), [t.who.tenant, "agent", t.agents[1], 6, user]
        )  # another agent

    insert = "INSERT INTO nexoro.token_reservations (id, tenant_id, idempotency_key, task_id, agent_id, step_id, attempt, turn, tokens, platform, expires_at{extra}) VALUES (%s, %s, %s, %s, %s, %s, 1, 0, %s, false, now() + interval '5 minutes'{values})"

    def reservation(
        key: str, tokens: int = 5, task: UUID | None = None, extra: str = ""
    ) -> tuple[str, list[Any]]:
        columns, values = (
            (", " + extra.split("=")[0], ", " + extra.split("=")[1]) if extra else ("", "")
        )
        return (
            insert.format(extra=columns, values=values),
            [uuid4(), t.who.tenant, key, task or t.task_id, t.agents[0], t.step_id, tokens],
        )

    with c.admin() as conn:
        sql, params = reservation("good")
        conn.execute(sql.encode(), params)
    for state, built in (
        ("23505", reservation("good")),  # the key is unique per tenant
        ("23514", reservation("zero", tokens=0)),
        ("23514", reservation("bad key!")),
        ("23503", reservation("ghost", task=uuid4())),
        (
            "23514",
            reservation("c1", extra="status='committed'"),
        ),  # committed needs its actual tokens
        ("23514", reservation("c2", extra="status='sideways'")),
        ("23514", reservation("c3", extra="settled_at=now()")),  # reserved is not settled
    ):
        expect_sqlstate(c, state, built[0], built[1])
    with c.admin() as conn:  # the same key in another tenant is its own row
        conn.execute(
            insert.format(extra="", values="").encode(),
            [uuid4(), other.who.tenant, "good", other.task_id, other.agents[0], other.step_id, 5],
        )
    with c.admin() as conn:
        conn.execute(
            b"INSERT INTO nexoro.platform_counters (id) VALUES (true) ON CONFLICT DO NOTHING"
        )
    expect_sqlstate(c, "23505", "INSERT INTO nexoro.platform_counters (id) VALUES (true)", [])
    expect_sqlstate(c, "23514", "INSERT INTO nexoro.platform_counters (id) VALUES (false)", [])
    expect_sqlstate(c, "23514", "UPDATE nexoro.platform_counters SET reserved_tokens = -1", [])
    expect_sqlstate(c, "23514", "UPDATE nexoro.platform_counters SET used_tokens = -1", [])


def test_rollback_refuses_while_budgets_or_reservations_exist_and_then_reapplies(
    fresh_cluster: Cluster,
) -> None:
    cluster = fresh_cluster
    cluster.migrate("base", HEAD)
    cluster.add_signing_key()
    s = Stack(cluster)
    try:
        t = tenant(s)
        s.usage.set_token_budget(t.p, BudgetScope.TENANT, None, 100)
        assert reserve(s, t, "k", 10).reservation is not None
    finally:
        s.engine.dispose()
    with pytest.raises(psycopg.Error) as refused:
        cluster.run_statements(rollback_statements(HEAD, "cv1_0001"))
    assert "bg1 downgrade refused" in str(refused.value)
    assert scalar(cluster, "SELECT count(*) FROM nexoro.token_budgets") == 1  # nothing was dropped
    assert scalar(cluster, "SELECT count(*) FROM nexoro.token_reservations") == 1
    assert scalar(cluster, "SELECT version_num FROM nexoro_migrations.alembic_version") == HEAD
    with cluster.admin() as conn:  # data removed by the operator: the rollback may now proceed
        conn.execute(b"ALTER TABLE nexoro.token_reservations NO FORCE ROW LEVEL SECURITY")
        conn.execute(b"ALTER TABLE nexoro.token_budgets NO FORCE ROW LEVEL SECURITY")
        conn.execute(b"DELETE FROM nexoro.token_reservations")
        conn.execute(b"DELETE FROM nexoro.token_budgets")
    cluster.run_statements(rollback_statements(HEAD, "cv1_0001"))
    assert scalar(cluster, "SELECT to_regclass('nexoro.token_reservations') IS NULL") is True
    assert scalar(cluster, "SELECT to_regclass('nexoro.platform_counters') IS NULL") is True
    cluster.migrate("cv1_0001", HEAD)  # and the migration applies again
    assert scalar(cluster, "SELECT to_regclass('nexoro.token_budgets') IS NOT NULL") is True


def test_a_downgrade_also_refuses_while_a_platform_counter_is_nonzero(
    fresh_cluster: Cluster,
) -> None:
    cluster = fresh_cluster
    cluster.migrate("base", HEAD)
    with cluster.admin() as conn:
        conn.execute(
            b"INSERT INTO nexoro.platform_counters (id, reserved_tokens, used_tokens) VALUES (true, 0, 7)"
        )
    with pytest.raises(psycopg.Error) as refused:
        cluster.run_statements(rollback_statements(HEAD, "cv1_0001"))
    assert "bg1 downgrade refused" in str(refused.value)


# ---------------------------------------------------------------------------- tenant isolation


def test_rls_and_grants_isolate_tenants_and_make_reservations_append_and_settle_only(
    stack: Stack,
) -> None:
    a, b = tenant(stack), tenant(stack)
    set_limits(stack, a, 100)
    set_limits(stack, b, 50)
    assert reserve(stack, a, "ka", 10).reservation is not None
    assert reserve(stack, b, "kb", 10).reservation is not None
    for who, other in ((a, b), (b, a)):
        assert stack.read(who.who, "SELECT DISTINCT tenant_id FROM nexoro.token_budgets") == [
            (who.who.tenant,)
        ]
        assert stack.read(who.who, "SELECT DISTINCT tenant_id FROM nexoro.token_reservations") == [
            (who.who.tenant,)
        ]
        assert (
            stack.read(
                who.who,
                "SELECT 1 FROM nexoro.token_reservations WHERE tenant_id = %s",
                (other.who.tenant,),
            )
            == []
        )
    with stack.engine.begin() as conn:  # the application role with no tenant context sees nothing
        for table in ("token_budgets", "token_reservations"):
            assert conn.exec_driver_sql(f"SELECT count(*) FROM nexoro.{table}").scalar() == 0
    with pytest.raises(DbError) as foreign:  # A's context writing a budget row that claims B
        stack.sql(
            a.who,
            "INSERT INTO nexoro.token_budgets (tenant_id, scope, token_limit, created_by) VALUES (%s, 'tenant', 1, %s)",
            (b.who.tenant, a.who.user),
        )
    assert foreign.value.code == "42501"
    assert (  # another tenant's rows are invisible: nothing to update or delete
        stack.sql(
            b.who,
            "UPDATE nexoro.token_reservations SET status = 'released', settled_at = now(), release_reason = 'x' WHERE tenant_id = %s",
            (a.who.tenant,),
        )
        == 0
    )
    assert (
        stack.sql(b.who, "DELETE FROM nexoro.token_budgets WHERE tenant_id = %s", (a.who.tenant,))
        == 0
    )
    for statement in (
        "DELETE FROM nexoro.token_reservations WHERE tenant_id = %s",
        "UPDATE nexoro.token_reservations SET tokens = 1 WHERE tenant_id = %s",
        "UPDATE nexoro.token_reservations SET tenant_id = tenant_id WHERE tenant_id = %s",
        "UPDATE nexoro.token_budgets SET scope = 'agent' WHERE tenant_id = %s",
        "UPDATE nexoro.token_budgets SET tenant_id = tenant_id WHERE tenant_id = %s",
    ):
        with pytest.raises(DbError) as denied:
            stack.sql(a.who, statement, (a.who.tenant,))
        assert denied.value.code == "42501", statement
    assert (
        stack.sql(
            a.who,
            "UPDATE nexoro.token_budgets SET token_limit = 90, updated_at = now() WHERE tenant_id = %s",
            (a.who.tenant,),
        )
        == 1
    )
    assert held(stack, a) == 10 and held(stack, b) == 10  # nothing leaked or changed


def test_tenants_have_their_own_keys_limits_settlement_and_recovery(stack: Stack) -> None:
    a, b = tenant(stack), tenant(stack)
    set_limits(stack, a, 10)
    assert reserve(stack, a, "same", 10).reservation is not None
    free = reserve(stack, b, "same", 10**6)  # B has no budget: its own key, nothing reserved
    assert (free.budgeted, free.reservation, free.replayed) == (False, None, False)
    assert reserve(stack, a, "x", 1).denied is not None  # A's limit does not leak to B
    assert stack.usage.commit_reservation(b.p, "same", 3) is None  # B cannot settle A's key
    assert stack.usage.release_reservation(b.p, "same") is None
    assert db_rows(stack, a) == [("reserved",)]
    with stack.cluster.admin() as conn:
        conn.execute(
            b"UPDATE nexoro.token_reservations SET expires_at = now() - interval '1 minute' WHERE tenant_id = %s",
            [a.who.tenant],
        )
    assert stack.usage.recover_abandoned(b.p) == 0  # B recovers only B's own
    assert db_rows(stack, a) == [("reserved",)]
    assert stack.usage.recover_abandoned(a.p) == 1
    assert db_rows(stack, a, "status, release_reason") == [("released", "abandoned")]


# ---------------------------------------------------------------------------- arithmetic with the real ledger


def test_used_comes_from_the_ledger_per_tenant_and_per_agent_and_only_model_tokens(
    stack: Stack,
) -> None:
    t = tenant(stack, 2)
    spend(stack, t, 1000, 250)  # the task runs as agent 0
    stack.usage.record(  # not a model token: never counted
        t.p,
        UsageCreate(
            category=Category.EXTERNAL_API,
            quantity=1_000_000,
            unit="request",
            source="it",
            idempotency_key=f"api:{uuid4()}",
        ),
    )
    set_limits(stack, t, 1300, a0=1300, a1=300)
    d = reserve(stack, t, "x", 51, agent=0).denied
    assert d is not None and (d.scope, d.limit, d.used, d.reserved, d.remaining, d.requested) == (
        BudgetScope.AGENT,
        1300,
        1250,
        0,
        50,
        51,
    )
    assert reserve(stack, t, "y", 50, agent=0).reservation is not None
    other = reserve(stack, t, "z", 51, agent=1)  # agent 1 used nothing: its own limit allows 300,
    assert (
        other.denied is not None and other.denied.scope is BudgetScope.TENANT
    )  # the tenant does not
    assert (other.denied.used, other.denied.reserved) == (1250, 50)
    assert reserve(stack, t, "w", 1, agent=1).denied is not None  # the tenant is now full
    assert held(stack, t) == 50  # denials wrote nothing


def test_a_fenced_reservation_of_a_stale_worker_writes_nothing(stack: Stack) -> None:
    t = tenant(stack)
    set_limits(stack, t, 1000)
    claimed = stack.claim(t.who, "w1")
    assert claimed is not None
    live = ClaimFence(task_id=claimed.id, worker="w1", attempt=claimed.attempts)
    stale = ClaimFence(task_id=claimed.id, worker="w2", attempt=claimed.attempts)
    with pytest.raises(StaleClaimError):
        stack.usage.reserve_tokens(t.p, rq(t, "stale", 10), stale)
    assert db_rows(stack, t) == []
    ok = stack.usage.reserve_tokens(t.p, rq(t, "live", 10), live)
    assert ok.reservation is not None and db_rows(stack, t) == [("reserved",)]


def test_no_budget_writes_no_row_and_a_removed_limit_is_unlimited_again(stack: Stack) -> None:
    t = tenant(stack)
    free = reserve(stack, t, "free", 10**9)
    assert (free.budgeted, free.reservation, free.denied) == (False, None, None)
    assert db_rows(stack, t) == []
    set_limits(stack, t, 5)
    assert reserve(stack, t, "x", 6).denied is not None
    stack.usage.set_token_budget(t.p, BudgetScope.TENANT, None, None)
    assert db_rows(stack, t) == []  # the denial wrote nothing
    assert (
        scalar(
            stack.cluster,
            "SELECT count(*) FROM nexoro.token_budgets WHERE tenant_id = %s",
            [t.who.tenant],
        )
        == 0
    )
    assert reserve(stack, t, "x", 6).budgeted is False
    with pytest.raises(Exception):  # noqa: B017, PT011 - another tenant's agent: refused by the FK
        stack.usage.set_token_budget(t.p, BudgetScope.AGENT, tenant(stack).agents[0], 5)
    assert stack.usage.token_budgets(t.p) == []


# ---------------------------------------------------------------------------- real concurrency


def test_concurrent_reservations_never_exceed_a_tenant_limit(stack: Stack) -> None:
    t = tenant(stack)
    set_limits(stack, t, 1000)
    results = threads(30, lambda i: reserve(stack, t, f"c{i}", 100))
    assert not [r for r in results if isinstance(r, BaseException)], results
    granted = [r for r in results if r.reservation is not None]
    denied = [r for r in results if r.denied is not None]
    assert (len(granted), len(denied)) == (10, 20)  # exactly what fits, never one more
    assert held(stack, t) == 1000
    assert all(d.denied.scope is BudgetScope.TENANT and d.denied.resumable is False for d in denied)
    assert all(d.denied.used + d.denied.reserved + d.denied.requested > 1000 for d in denied)
    assert len(db_rows(stack, t)) == 10


def test_two_agents_of_one_tenant_compete_for_the_tenant_budget_in_parallel(stack: Stack) -> None:
    t = tenant(stack, 2)
    set_limits(stack, t, 500)
    results = threads(24, lambda i: reserve(stack, t, f"c{i}", 50, agent=i % 2))
    assert not [r for r in results if isinstance(r, BaseException)], results
    assert sum(r.reservation is not None for r in results) == 10
    assert held(stack, t) == 500
    by_agent = dict(
        rows(
            stack.cluster,
            "SELECT agent_id, count(*) FROM nexoro.token_reservations WHERE tenant_id = %s GROUP BY agent_id",
            [t.who.tenant],
        )
    )
    assert sum(by_agent.values()) == 10 and set(by_agent) <= set(t.agents)


def test_concurrent_reservations_never_exceed_an_agent_limit_and_leave_the_other_agent_alone(
    stack: Stack,
) -> None:
    t = tenant(stack, 2)
    set_limits(stack, t, 100_000, a0=300)
    results = threads(24, lambda i: reserve(stack, t, f"c{i}", 50, agent=i % 2))
    assert not [r for r in results if isinstance(r, BaseException)], results
    zero = [r for k, r in enumerate(results) if k % 2 == 0]
    one = [r for k, r in enumerate(results) if k % 2 == 1]
    assert sum(r.reservation is not None for r in zero) == 6  # agent 0: 300 / 50
    assert all(
        r.denied is not None and r.denied.scope is BudgetScope.AGENT
        for r in zero
        if r.reservation is None
    )
    assert all(r.reservation is not None for r in one)  # agent 1 has no limit of its own
    assert held(stack, t) == 6 * 50 + 12 * 50


def test_concurrent_reservations_never_exceed_the_platform_limit_across_tenants(
    stack: Stack,
) -> None:
    a, b = tenant(stack), tenant(stack)  # neither has a budget: only the platform limit applies
    reserved, used = counters(stack)
    limit = reserved + used + 400
    results = threads(
        20, lambda i: reserve(stack, a if i % 2 else b, f"c{i}", 50, platform_limit=limit)
    )
    assert not [r for r in results if isinstance(r, BaseException)], results
    granted = [r for r in results if r.reservation is not None]
    assert len(granted) == 8 and all(r.reservation.platform for r in granted if r.reservation)
    assert all(
        r.denied is not None and r.denied.scope is BudgetScope.PLATFORM
        for r in results
        if r.reservation is None
    )
    assert counters(stack) == (reserved + 400, used)
    assert held(stack, a) + held(stack, b) == 400


def test_the_same_key_reserved_concurrently_holds_exactly_once(stack: Stack) -> None:
    t = tenant(stack)
    set_limits(stack, t, 100)
    results = threads(12, lambda i: reserve(stack, t, "dup", 60))
    assert not [r for r in results if isinstance(r, BaseException)], results
    assert sum(not r.replayed for r in results) == 1  # exactly one winner
    assert sum(r.replayed for r in results) == 11
    assert len({r.reservation.id for r in results if r.reservation}) == 1
    assert held(stack, t) == 60 and len(db_rows(stack, t)) == 1
    assert reserve(stack, t, "next", 40).reservation is not None  # the 40 left are free


def test_concurrent_duplicate_keys_on_a_denied_request_write_nothing(stack: Stack) -> None:
    t = tenant(stack)
    set_limits(stack, t, 10)
    results = threads(8, lambda i: reserve(stack, t, "dup", 11))
    assert all(isinstance(r, ReserveResult) and r.denied is not None for r in results), results
    assert db_rows(stack, t) == []


def test_concurrent_commit_and_release_of_one_key_settle_it_exactly_once(stack: Stack) -> None:
    t = tenant(stack)
    reserved0, used0 = counters(stack)
    limit = reserved0 + used0 + 1000
    assert reserve(stack, t, "k", 100, platform_limit=limit).reservation is not None

    def settle(i: int) -> Any:
        if i % 2:
            return stack.usage.commit_reservation(t.p, "k", 40)
        return stack.usage.release_reservation(t.p, "k")

    results = threads(10, settle)
    assert not [r for r in results if isinstance(r, BaseException)], results
    [(status, actual)] = db_rows(stack, t, "status, actual_tokens")
    assert status in ("committed", "released")
    assert (status == "committed") == (actual == 40)
    assert {r.status for r in results if r is not None} == {ReservationStatus(status)}  # one winner
    reserved, used = counters(stack)
    assert (reserved, used) == (reserved0, used0 + (40 if status == "committed" else 0))


# ---------------------------------------------------------------------------- settlement, recovery, counters


def test_commit_and_release_are_idempotent_and_free_the_hold(stack: Stack) -> None:
    t = tenant(stack)
    set_limits(stack, t, 100)
    reserve(stack, t, "a", 60)
    reserve(stack, t, "b", 40)
    assert reserve(stack, t, "c", 1).denied is not None
    first = stack.usage.commit_reservation(t.p, "a", 25)
    again = stack.usage.commit_reservation(t.p, "a", 99)
    assert first is not None and again is not None
    assert (again.status, again.actual_tokens, again.settled_at) == (
        ReservationStatus.COMMITTED,
        25,
        first.settled_at,
    )
    keep = stack.usage.release_reservation(t.p, "a")  # a committed reservation is never released
    assert keep is not None and keep.status is ReservationStatus.COMMITTED
    gone = stack.usage.release_reservation(t.p, "b", "call_failed")
    again2 = stack.usage.release_reservation(t.p, "b", "other")
    assert gone is not None and again2 is not None
    assert (again2.status, again2.release_reason) == (ReservationStatus.RELEASED, "call_failed")
    late = stack.usage.commit_reservation(t.p, "b", 5)  # released then committed: unchanged
    assert (
        late is not None
        and late.status is ReservationStatus.RELEASED
        and late.actual_tokens is None
    )
    assert held(stack, t) == 0
    assert (
        reserve(stack, t, "d", 100).reservation is not None
    )  # nothing is held, the ledger is empty
    assert stack.usage.commit_reservation(t.p, "ghost", 1) is None
    assert stack.usage.release_reservation(t.p, "ghost") is None
    assert reserve(stack, t, "a", 60).replayed is True  # a settled key still replays


def test_expired_reservations_stop_counting_and_are_recovered_once(stack: Stack) -> None:
    t = tenant(stack)
    set_limits(stack, t, 100)
    reserved0, used0 = counters(stack)
    limit = reserved0 + used0 + 100
    assert reserve(stack, t, "old", 100, platform_limit=limit).reservation is not None
    assert reserve(stack, t, "blocked", 1, platform_limit=limit).denied is not None
    with stack.cluster.admin() as conn:  # the worker died: the hold's time is up
        conn.execute(
            b"UPDATE nexoro.token_reservations SET expires_at = now() - interval '1 minute' WHERE tenant_id = %s AND idempotency_key = 'old'",
            [t.who.tenant],
        )
    assert counters(stack) == (reserved0 + 100, used0)  # not yet recovered: the counter still holds
    new = reserve(stack, t, "new", 100)  # tenant scope: the expired hold no longer counts
    assert new.reservation is not None and new.reservation.platform is False
    assert stack.usage.recover_abandoned(t.p) == 1
    assert stack.usage.recover_abandoned(t.p) == 0
    assert db_rows(stack, t, "idempotency_key, status, release_reason") == [
        ("old", "released", "abandoned"),
        ("new", "reserved", None),
    ]
    assert counters(stack) == (reserved0, used0)  # the platform hold went back exactly once
    late = stack.usage.commit_reservation(
        t.p, "old", 7
    )  # the call that outlived its hold reports in
    # recovered as abandoned: the late commit still books the real spend, once, without freeing twice
    assert late is not None and late.status is ReservationStatus.COMMITTED
    assert late.actual_tokens == 7
    assert counters(stack) == (reserved0, used0 + 7)
    assert stack.usage.commit_reservation(t.p, "old", 99) == late
    assert counters(stack) == (reserved0, used0 + 7)


def test_platform_counters_stay_consistent_with_the_reservation_rows(stack: Stack) -> None:
    t = tenant(stack)
    reserved0, used0 = counters(stack)
    limit = reserved0 + used0 + 10_000
    for i in range(6):
        assert reserve(stack, t, f"p{i}", 100 + i, platform_limit=limit).reservation is not None
    assert counters(stack) == (reserved0 + sum(100 + i for i in range(6)), used0)
    for i in (0, 1):
        stack.usage.commit_reservation(t.p, f"p{i}", 10 * (i + 1))  # 10 + 20 really used
    for i in (2, 3):
        stack.usage.release_reservation(t.p, f"p{i}")
    stack.usage.commit_reservation(t.p, "p0", 999)  # repeats move nothing
    stack.usage.release_reservation(t.p, "p1")
    held_now = int(
        scalar(
            stack.cluster,
            "SELECT coalesce(sum(tokens), 0) FROM nexoro.token_reservations WHERE tenant_id = %s AND platform AND status = 'reserved'",
            [t.who.tenant],
        )
    )
    assert held_now == 104 + 105
    assert counters(stack) == (reserved0 + held_now, used0 + 30)
    remaining = limit - (reserved0 + held_now) - (used0 + 30)
    assert reserve(stack, t, "fits", remaining, platform_limit=limit).reservation is not None
    d = reserve(stack, t, "over", 1, platform_limit=limit).denied
    assert d is not None and (d.scope, d.limit, d.remaining) == (BudgetScope.PLATFORM, limit, 0)
    assert d.used == used0 + 30
    assert counters(stack)[0] >= 0


# ---------------------------------------------------------------------------- the production worker


def _scripted_runtime(monkeypatch: pytest.MonkeyPatch) -> Any:
    from app.execution.runtime import build_runtime
    from app.llm.contracts import ModelResponse, Usage
    from app.llm.fake import ScriptedProvider

    provider = ScriptedProvider(
        *[
            ModelResponse(
                text="ok",
                stop_reason="end_turn",
                usage=Usage(input_tokens=11, output_tokens=7),
                model="m-nano",
            )
            for _ in range(4)
        ]
    )
    _scripted(monkeypatch, provider)
    return provider, build_runtime


def test_the_production_worker_is_denied_by_a_tenant_budget_and_commits_within_one(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.agents.service import AgentService
    from app.tasks.models import TaskCreate
    from app.worker import Worker

    provider, build_runtime = _scripted_runtime(monkeypatch)
    svc_a, svc_b = stack.member(role="member"), stack.member(role="member")
    owner_a, owner_b = stack.member(svc_a.tenant), stack.member(svc_b.tenant)
    agents = AgentService(stack.agents)
    steps = [{"title": "s", "input": STEP}]
    tasks: dict[str, Any] = {}
    for label, owner in (("tight", owner_a), ("roomy", owner_b)):
        agent = agents.create(
            principal_of(owner), AgentCreate(name=label, instructions="You work.", tier="nano")
        ).id
        tasks[label] = (
            owner,
            agent,
            stack.tasks.create(
                principal_of(owner), TaskCreate(title=label, agent_id=agent, steps=steps)
            ),
        )
    stack.usage.set_token_budget(
        principal_of(owner_a), BudgetScope.TENANT, None, 40
    )  # < 50 + prompt
    stack.usage.set_token_budget(principal_of(owner_b), BudgetScope.TENANT, None, 100_000)
    env = _worker_env(stack.cluster, [svc_a, svc_b], [svc_a, svc_b], {})
    runtime = build_runtime(env, stack.cluster.app_engine(), worker="it-budget-worker")
    try:
        for _ in range(6):
            if not Worker(runtime.dispatcher, 0.1).run_once():
                break
        c = stack.cluster
        tight, roomy = tasks["tight"][2], tasks["roomy"][2]
        [(status, code, message)] = rows(
            c,
            "SELECT status, error_code, error_message FROM nexoro.tasks WHERE id = %s",
            [tight.id],
        )
        assert (status, code) == ("failed", "token_budget_exhausted")
        body = json.loads(message)
        keys = {"scope", "limit", "used", "reserved", "remaining", "requested", "resumable"}
        assert keys <= set(body) <= keys | {"resets_at"} and body.get("resets_at") is None
        assert (
            body["scope"],
            body["limit"],
            body["used"],
            body["reserved"],
            body["remaining"],
        ) == (
            "tenant",
            40,
            0,
            0,
            40,
        )
        assert body["requested"] > 50 and body["resumable"] is False
        step_message = scalar(
            c, "SELECT error_message FROM nexoro.task_steps WHERE task_id = %s", [tight.id]
        )
        assert json.loads(step_message) == body
        assert db_rows(stack, Tenant(owner_a, [], tight.id, tight.id)) == []  # nothing reserved
        assert rows(c, "SELECT status FROM nexoro.tasks WHERE id = %s", [roomy.id]) == [
            ("completed",)
        ]
        assert rows(
            c,
            "SELECT status, actual_tokens, tokens >= 50, platform FROM nexoro.token_reservations WHERE tenant_id = %s",
            [owner_b.tenant],
        ) == [
            ("committed", 18, True, False)
        ]  # reserved, recorded, then committed with the actual tokens
        assert (
            scalar(
                c,
                "SELECT sum(quantity)::int FROM nexoro.usage_records WHERE task_id = %s AND category LIKE 'model_%%'",
                [roomy.id],
            )
            == 18
        )
        assert len(provider.requests) == 1  # tenant A never reached the provider
        assert {r.tenant_id for r in provider.requests} == {svc_b.tenant}
    finally:
        runtime.close()


def test_the_production_worker_honours_the_platform_limit_from_its_environment(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.agents.service import AgentService
    from app.tasks.models import TaskCreate
    from app.worker import Worker

    provider, build_runtime = _scripted_runtime(monkeypatch)
    svc = stack.member(role="member")
    owner = stack.member(svc.tenant)
    agent = (
        AgentService(stack.agents)
        .create(principal_of(owner), AgentCreate(name="n", instructions="You work.", tier="nano"))
        .id
    )
    task = stack.tasks.create(
        principal_of(owner),
        TaskCreate(title="t", agent_id=agent, steps=[{"title": "s", "input": STEP}]),
    )
    env = _worker_env(stack.cluster, [svc], [svc], {}) | {"NEXORO_PLATFORM_TOKEN_LIMIT": "1"}
    runtime = build_runtime(env, stack.cluster.app_engine(), worker="it-platform-worker")
    try:
        assert Worker(runtime.dispatcher, 0.1).run_once() is True
        [(status, code, message)] = rows(
            stack.cluster,
            "SELECT status, error_code, error_message FROM nexoro.tasks WHERE id = %s",
            [task.id],
        )
        assert (status, code) == ("failed", "token_budget_exhausted")
        body = json.loads(message)
        assert set(body) == {"scope", "requested", "resumable"}  # no totals: they span tenants
        assert (body["scope"], body["resumable"]) == ("platform", False)
        assert provider.requests == []
        assert (
            scalar(
                stack.cluster,
                "SELECT count(*) FROM nexoro.token_reservations WHERE tenant_id = %s",
                [owner.tenant],
            )
            == 0
        )  # a denied call reserves nothing
    finally:
        runtime.close()
