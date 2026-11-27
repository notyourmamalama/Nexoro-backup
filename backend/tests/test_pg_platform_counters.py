# ruff: noqa: E501, F811, S608
"""bg2_0001 on a REAL PostgreSQL (marker pgreal): the platform token counters can no longer be read or
written by the application role, and only move together with the platform reservation rows.

Regression for the 2026-11-26 finding: ``nexoro_app`` could read and overwrite
``nexoro.platform_counters`` with NO signed context. Every probe here runs as the real ``nexoro_app``
login role; contexts are signed by the production signer for the connection's own transaction."""

import time
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from app.db.migrate import HEAD, rollback_statements
from app.db.principal_context import ContextKey
from app.db.tenant_context import TenantContextSigner
from tests.pg_support import APP_PASSWORD, KEY_ID, KEY_SECRET, Cluster, Member, rows, scalar
from tests.test_pg_budgets import Tenant, counters, reserve, tenant
from tests.test_pg_integration import (  # noqa: F401 - the shared fixtures
    Stack,
    fresh_cluster,
    pg_cluster,
    stack,
)

pytestmark = pytest.mark.pgreal

KEY = ContextKey(KEY_ID, KEY_SECRET)
RESERVE_CALL = (
    "SELECT * FROM nexoro_sec.platform_reserve(gen_random_uuid(), %s, %s, %s, %s, 1, 0, %s, %s, %s)"
)
COUNTER_CALLS = {
    "read": ("SELECT * FROM nexoro_sec.platform_read()", ()),
    "recover": ("SELECT nexoro_sec.platform_recover()", ()),
    "settle": ("SELECT * FROM nexoro_sec.platform_settle('k', 'committed', 1, NULL)", ()),
    "late_commit": ("SELECT * FROM nexoro_sec.platform_late_commit('k', 1)", ()),
}


def as_app(cluster: Cluster, work: Callable[[psycopg.Connection[Any]], Any]) -> str:
    """Run ``work`` in one transaction of the REAL application login role; report ``ok`` or SQLSTATE."""
    conn = psycopg.connect(
        host="127.0.0.1", port=cluster.port, user="nexoro_app", password=APP_PASSWORD,
        dbname=cluster.dbname,
    )  # fmt: skip
    try:
        work(conn)
        return "ok"
    except psycopg.Error as exc:
        return str(exc.sqlstate)
    finally:
        conn.rollback()
        conn.close()


def sign(
    conn: psycopg.Connection[Any], who: Tenant, *, txid_shift: int = 0, age: float = 0.0
) -> None:
    txid = conn.execute("SELECT txid_current()").fetchone()[0] + txid_shift  # type: ignore[index]
    token = TenantContextSigner(KEY, clock=lambda: time.time() - age).sign(
        who.who.user, who.who.tenant, txid
    )
    conn.execute("SELECT set_config('app.ctx', %s, true)", [token])


def signed_run(
    cluster: Cluster,
    who: Tenant,
    statement: str,
    params: Any = (),
    *,
    txid_shift: int = 0,
    age: float = 0.0,
) -> str:
    """One statement as ``nexoro_app`` under a freshly signed tenant context (SQLSTATE or ``ok``)."""

    def work(k: psycopg.Connection[Any]) -> None:
        sign(k, who, txid_shift=txid_shift, age=age)
        k.execute(statement, params)

    return as_app(cluster, work)


def platform_reserved(stack: Stack, who: Tenant, key: str, tokens: int = 100) -> int:
    granted = reserve(stack, who, key, tokens, platform_limit=10**6)
    assert granted.reservation is not None and granted.reservation.platform
    return tokens


# ---------------------------------------------------------------------------- the defect itself


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT * FROM nexoro.platform_counters",
        "INSERT INTO nexoro.platform_counters (reserved_tokens, used_tokens) VALUES (0, 0)",
        "UPDATE nexoro.platform_counters SET used_tokens = 9000000000000000000",
        "UPDATE nexoro.platform_counters SET reserved_tokens = 0",
        "DELETE FROM nexoro.platform_counters",
        "TRUNCATE nexoro.platform_counters",
    ],
)
def test_the_application_role_has_no_access_to_the_counters_with_or_without_a_context(
    stack: Stack, statement: str
) -> None:
    t = tenant(stack)
    platform_reserved(stack, t, "seed")
    before = counters(stack)
    assert as_app(stack.cluster, lambda k: k.execute(statement)) == "42501"  # no context at all
    assert signed_run(stack.cluster, t, statement) == "42501"  # and with a valid one
    assert counters(stack) == before


@pytest.mark.parametrize("name", sorted(COUNTER_CALLS))
def test_every_counter_function_refuses_without_a_valid_signed_tenant_context(
    stack: Stack, name: str
) -> None:
    t = tenant(stack)
    statement, params = COUNTER_CALLS[name]
    assert as_app(stack.cluster, lambda k: k.execute(statement, params)) == "42501"  # no context

    def garbage(k: psycopg.Connection[Any]) -> None:
        k.execute("SELECT set_config('app.ctx', 'x.y.z', true)")
        k.execute(statement, params)

    assert as_app(stack.cluster, garbage) == "42501"
    assert signed_run(stack.cluster, t, statement, params, txid_shift=1) == "42501"  # replayed
    assert signed_run(stack.cluster, t, statement, params, age=300) == "42501"  # expired
    assert signed_run(stack.cluster, t, statement, params) == "ok"  # the normal path works


def test_a_valid_signature_for_a_non_member_tenant_is_refused(stack: Stack) -> None:
    t, other = tenant(stack), tenant(stack)
    foreign = Tenant(Member(other.who.tenant, t.who.user, "owner"), t.agents, t.task_id, t.step_id)
    assert signed_run(stack.cluster, foreign, COUNTER_CALLS["read"][0]) == "42501"


def test_the_application_role_cannot_write_or_edit_platform_reservation_rows_directly(
    stack: Stack,
) -> None:
    t = tenant(stack)
    platform_reserved(stack, t, "p1")
    before = counters(stack)
    fields = "(id, tenant_id, idempotency_key, task_id, agent_id, step_id, attempt, turn, tokens, platform, expires_at)"
    insert = f"INSERT INTO nexoro.token_reservations {fields} VALUES (gen_random_uuid(), %s, 'forged', %s, %s, %s, 1, 0, 5, true, now() + interval '5 minutes')"
    args = [t.who.tenant, t.task_id, t.agents[0], t.step_id]
    assert signed_run(stack.cluster, t, insert, args) == "42501"
    changed: list[int] = []

    def edit(k: psycopg.Connection[Any]) -> None:
        sign(k, t)
        changed.append(
            k.execute(
                "UPDATE nexoro.token_reservations SET status = 'released', settled_at = now(), release_reason = 'x' WHERE tenant_id = %s AND platform",
                [t.who.tenant],
            ).rowcount
        )

    assert as_app(stack.cluster, edit) == "ok" and changed == [0]  # the row is invisible to UPDATE
    assert counters(stack) == before
    assert (
        scalar(
            stack.cluster,
            "SELECT status FROM nexoro.token_reservations WHERE tenant_id = %s AND platform",
            [t.who.tenant],
        )
        == "reserved"
    )
    # ordinary (non-platform) rows are still the application role's own business
    plain = insert.replace("5, true", "5, false")
    assert signed_run(stack.cluster, t, plain, args) == "ok"


# ---------------------------------------------------------------------------- bound to the rows


def test_one_tenant_can_neither_settle_nor_see_the_hold_of_another(stack: Stack) -> None:
    a, b = tenant(stack), tenant(stack)
    platform_reserved(stack, a, "a1", 70)
    before = counters(stack)
    settled: list[Any] = []

    def try_settle(k: psycopg.Connection[Any]) -> None:
        sign(k, b)
        settled.append(
            k.execute(
                "SELECT * FROM nexoro_sec.platform_settle('a1', 'committed', 70, NULL)"
            ).fetchall()
        )
        settled.append(
            k.execute("SELECT * FROM nexoro_sec.platform_late_commit('a1', 70)").fetchall()
        )

    assert as_app(stack.cluster, try_settle) == "ok" and settled == [[], []]
    assert counters(stack) == before
    assert (
        scalar(
            stack.cluster,
            "SELECT status FROM nexoro.token_reservations WHERE tenant_id = %s AND idempotency_key = 'a1'",
            [a.who.tenant],
        )
        == "reserved"
    )


def test_the_counters_move_only_by_the_stored_row_never_by_a_caller_number(stack: Stack) -> None:
    t = tenant(stack)
    start = counters(stack)  # the shared cluster keeps earlier tests' totals

    def plus(reserved: int, used: int) -> tuple[int, int]:
        return (start[0] + reserved, start[1] + used)

    platform_reserved(stack, t, "m1", 100)
    assert counters(stack) == plus(100, 0)
    # a caller cannot name the amount that is released: it comes from the stored row
    assert stack.usage.commit_reservation(t.p, "m1", 40) is not None
    assert counters(stack) == plus(0, 40)
    # settling twice, or settling an unknown key, moves nothing
    stack.usage.commit_reservation(t.p, "m1", 40)
    stack.usage.release_reservation(t.p, "nope")
    assert counters(stack) == plus(0, 40)


def expire(stack: Stack, who: Tenant, key: str) -> None:
    with stack.cluster.admin() as conn:  # the worker died: the hold's time is up
        conn.execute(
            b"UPDATE nexoro.token_reservations SET expires_at = now() - interval '1 minute' WHERE tenant_id = %s AND idempotency_key = %s",
            [who.who.tenant, key],
        )


def status_of(stack: Stack, who: Tenant, key: str) -> Any:
    return rows(
        stack.cluster,
        "SELECT status, release_reason FROM nexoro.token_reservations WHERE tenant_id = %s AND idempotency_key = %s",
        [who.who.tenant, key],
    )


def test_one_tenant_cannot_recover_the_expired_holds_of_another(stack: Stack) -> None:
    a, b = tenant(stack), tenant(stack)
    platform_reserved(stack, a, "r1", 60)
    expire(stack, a, "r1")
    before = counters(stack)
    recovered: list[Any] = []

    def recover_as_b(k: psycopg.Connection[Any]) -> None:
        sign(k, b)
        recovered.append(k.execute("SELECT nexoro_sec.platform_recover()").fetchone()[0])  # type: ignore[index]

    assert as_app(stack.cluster, recover_as_b) == "ok" and recovered == [0]
    assert counters(stack) == before  # A's hold was not given back by B
    assert status_of(stack, a, "r1") == [("reserved", None)]
    assert stack.usage.recover_abandoned(a.p) == 1  # the owner can
    assert status_of(stack, a, "r1") == [("released", "abandoned")]
    assert counters(stack) == (before[0] - 60, before[1])


def test_one_tenant_cannot_book_a_late_commit_on_the_abandoned_hold_of_another(
    stack: Stack,
) -> None:
    a, b = tenant(stack), tenant(stack)
    platform_reserved(stack, a, "l1", 60)
    expire(stack, a, "l1")
    assert (
        stack.usage.recover_abandoned(a.p) == 1
    )  # now abandoned: the only state a late commit applies to
    before = counters(stack)
    late: list[Any] = []

    def late_as_b(k: psycopg.Connection[Any]) -> None:
        sign(k, b)
        late.append(k.execute("SELECT * FROM nexoro_sec.platform_late_commit('l1', 55)").fetchall())

    assert as_app(stack.cluster, late_as_b) == "ok" and late == [[]]
    assert counters(stack) == before  # B booked no spend on A's hold
    assert status_of(stack, a, "l1") == [("released", "abandoned")]
    assert stack.usage.commit_reservation(a.p, "l1", 55) is not None  # A's own late commit works
    assert counters(stack) == (before[0], before[1] + 55)


@pytest.mark.parametrize(
    ("tokens", "limit", "ttl"),
    [
        (0, 10, 60),
        (-1, 10, 60),
        (10**9 + 1, 10, 60),
        (5, 0, 60),
        (5, 10**12 + 1, 60),
        (5, 10, 0),
        (5, 10, 3601),
    ],
)
def test_out_of_range_arguments_are_refused_before_anything_moves(
    stack: Stack, tokens: int, limit: int, ttl: int
) -> None:
    t = tenant(stack)
    before = counters(stack)
    args = ["bad", t.task_id, t.agents[0], t.step_id, tokens, limit, ttl]
    assert signed_run(stack.cluster, t, RESERVE_CALL, args) == "22023"
    assert counters(stack) == before


@pytest.mark.registry
def test_the_functions_are_owned_pinned_and_executable_only_by_the_intended_roles(
    pg_cluster: Cluster,
) -> None:
    found = {
        r[0]: r[1:]
        for r in rows(
            pg_cluster,
            "SELECT n.nspname || '.' || p.proname, pg_get_userbyid(p.proowner), p.prosecdef, p.proconfig::text, "
            "(SELECT string_agg(pg_get_userbyid(a.grantee), ',' ORDER BY pg_get_userbyid(a.grantee)) "
            "FROM aclexplode(p.proacl) a WHERE a.grantee <> p.proowner) "
            "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE p.proname LIKE 'platform\\_%%'",
        )
    }
    public = {
        "nexoro_sec.platform_" + n for n in ("reserve", "settle", "late_commit", "recover", "read")
    }
    impl = {
        "nexoro.platform_" + n + "_impl"
        for n in ("reserve", "settle", "late_commit", "recover", "read")
    }
    assert set(found) == public | impl
    for name, (owner, definer, config, executors) in found.items():
        assert definer is True and config == '{"search_path=pg_catalog, pg_temp"}', name
        if name in public:
            assert (owner, executors) == ("nexoro_sec_owner", "nexoro_app"), name
        else:
            assert (owner, executors) == ("nexoro_owner", "nexoro_sec_owner"), name


@pytest.mark.registry
def test_downgrade_restores_the_bg1_grants_keeps_the_data_and_the_migration_reapplies(
    fresh_cluster: Cluster,
) -> None:
    c = fresh_cluster
    c.migrate()  # the empty cluster only has the bootstrap
    c.run_statements(rollback_statements(HEAD, "cm1_0001"))
    assert (
        scalar(c, "SELECT has_table_privilege('nexoro_app', 'nexoro.platform_counters', 'SELECT')")
        is True
    )
    assert scalar(c, "SELECT count(*) FROM pg_proc WHERE proname LIKE 'platform\\_%%'") == 0
    assert (
        scalar(
            c,
            "SELECT count(*) FROM pg_policies WHERE tablename = 'token_reservations' AND NOT ('nexoro_app' = ANY(roles))",
        )
        == 0
    )
    c.migrate("cm1_0001", HEAD)
    assert (
        scalar(
            c,
            "SELECT has_any_column_privilege('nexoro_app', 'nexoro.platform_counters', 'SELECT, INSERT, UPDATE')",
        )
        is False
    )
