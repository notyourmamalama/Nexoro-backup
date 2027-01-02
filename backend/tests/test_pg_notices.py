# ruff: noqa: E501, F811
"""``nt1_0001`` on a real PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): a person's notification marks."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy.engine import Connection

from app.admin.notice_sql import MAX_READ, downgrade_statements, upgrade_statements
from app.core.security.contracts import PermissionDeniedError
from app.core.security.infrastructure import InfrastructureUnavailableError
from app.db.tenant_tx import run_in_tenant_transaction
from app.notices import PostgresNotices
from app.skills.errors import InvalidReferenceError
from tests.pg_support import Cluster, principal_of, scalar
from tests.test_pg_integration import (  # noqa: F401
    Stack,
    fresh_cluster,
    pg_cluster,
    stack,
)

pytestmark = pytest.mark.pgreal


@pytest.fixture
def notices(stack: Stack) -> PostgresNotices:
    return PostgresNotices(stack.engine, stack.signer)


def test_the_first_look_starts_the_record_and_later_looks_keep_it(
    stack: Stack, notices: PostgresNotices
) -> None:
    me = principal_of(stack.member(role="member"))
    first = notices.state(me)
    assert abs(datetime.now(UTC) - first.read_until) < timedelta(minutes=1)
    assert (first.read, first.off) == ([], [])
    assert notices.state(me) == first


def test_marks_belong_to_one_person_in_one_workspace(
    stack: Stack, notices: PostgresNotices
) -> None:
    person = stack.member(role="member")
    colleague, elsewhere = stack.member(person.tenant), stack.member()
    with stack.cluster.admin() as conn:
        conn.execute(
            "INSERT INTO nexoro.memberships (user_id, tenant_id, role, status) VALUES (%s, %s, 'member', 'active')",
            [person.user, elsewhere.tenant],
        )
    one = uuid4()
    notices.read(principal_of(person), None, [one])
    notices.choose(principal_of(person), ["ready"])
    mine = notices.state(principal_of(person))
    assert (mine.read, mine.off) == ([one], ["ready"])
    for other in (principal_of(colleague), principal_of(elsewhere)):
        state = notices.state(other)
        assert (state.read, state.off) == ([], [])
    # the same person in their other workspace
    marked = "SELECT count(*) FROM nexoro.memberships WHERE notices_read <> '{}'"
    assert scalar(stack.cluster, marked + " AND user_id = %s", [person.user]) == 1


def test_the_time_only_moves_forward_and_never_past_now(
    stack: Stack, notices: PostgresNotices
) -> None:
    me = principal_of(stack.member())
    start = notices.state(me).read_until
    assert notices.read(me, start - timedelta(days=1), []).read_until == start
    assert notices.read(me, None, [uuid4()]).read_until == start
    moved = notices.read(me, start + timedelta(days=1), []).read_until
    assert start < moved < start + timedelta(minutes=5)


def test_the_newest_ids_are_kept_once_each(stack: Stack, notices: PostgresNotices) -> None:
    me = principal_of(stack.member())
    old, rest = uuid4(), [uuid4() for _ in range(MAX_READ - 1)]
    assert notices.read(me, None, [old, *rest, old]).read == [*rest, old]
    new = uuid4()
    assert notices.read(me, None, [new]).read == [*rest[1:], old, new]


def test_two_devices_at_the_same_moment_lose_nothing(
    stack: Stack, notices: PostgresNotices
) -> None:
    me = principal_of(stack.member())
    ids = [uuid4() for _ in range(12)]
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda i: notices.read(me, None, [i]), ids))
    assert set(notices.state(me).read) == set(ids)


def test_viewers_and_removed_people_are_refused(stack: Stack, notices: PostgresNotices) -> None:
    viewer = principal_of(stack.member(role="viewer"))
    gone = stack.member(role="member")
    notices.state(principal_of(gone))
    with stack.cluster.admin() as conn:
        conn.execute(
            "UPDATE nexoro.memberships SET status = 'revoked' WHERE user_id = %s", [gone.user]
        )
    for who in (viewer, principal_of(gone)):
        for call in (
            partial(notices.state, who),
            partial(notices.read, who, None, [uuid4()]),
            partial(notices.choose, who, ["ready"]),
        ):
            with pytest.raises((PermissionDeniedError, InfrastructureUnavailableError)):
                call()


def test_the_database_itself_holds_the_limits(stack: Stack, notices: PostgresNotices) -> None:
    me = principal_of(stack.member())
    for bad in (["approval"], ["ready", "ready", "ready"], [None]):
        with pytest.raises(InvalidReferenceError):
            notices.choose(me, bad)  # type: ignore[arg-type]
    for sql in (
        "SELECT notices_read FROM nexoro.memberships",
        "UPDATE nexoro.memberships SET notices_off = '{}'",
    ):
        with pytest.raises(InfrastructureUnavailableError):
            run_in_tenant_transaction(
                stack.engine, stack.signer, me, partial(Connection.exec_driver_sql, statement=sql)
            )


def test_rollback_and_a_second_upgrade_are_clean(fresh_cluster: Cluster) -> None:
    def run(statements: Any) -> None:
        with fresh_cluster.admin() as conn, conn.transaction():
            for s in statements:
                conn.execute(s.sql)

    fresh_cluster.migrate()
    run(downgrade_statements())
    left = "SELECT count(*) FROM pg_attribute WHERE attrelid = 'nexoro.memberships'::regclass AND attname LIKE 'notices%%' AND NOT attisdropped"
    assert scalar(fresh_cluster, left, []) == 0
    run(upgrade_statements())
    assert scalar(fresh_cluster, left, []) == 3
