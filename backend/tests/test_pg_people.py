# ruff: noqa: E501, F811
"""``ac1_0001`` on a real PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): a person's own name."""

from typing import Any
from uuid import uuid4

import psycopg
import pytest

from app.admin.people_sql import downgrade_statements, upgrade_statements
from app.core.security.contracts import PermissionDeniedError
from app.core.security.infrastructure import InfrastructureUnavailableError
from app.db.tenant_tx import run_in_tenant_transaction
from app.people import PostgresPeople
from app.skills.errors import InvalidReferenceError
from tests.pg_support import Cluster, Member, principal_of, scalar
from tests.test_pg_integration import (  # noqa: F401
    Stack,
    fresh_cluster,
    pg_cluster,
    stack,
)

pytestmark = pytest.mark.pgreal


@pytest.fixture
def people(stack: Stack) -> PostgresPeople:
    return PostgresPeople(stack.engine, stack.signer)


@pytest.mark.parametrize("role", ["owner", "member", "viewer"])
def test_everyone_names_themselves_and_their_workspace_sees_it(
    stack: Stack, people: PostgresPeople, role: str
) -> None:
    person = stack.member(role=role)
    colleague = stack.member(person.tenant, "viewer")
    assert people.names(principal_of(colleague)) == {}
    people.rename_me(principal_of(person), "Zoë")
    people.rename_me(principal_of(person), "Zoë Ölmez")
    assert people.names(principal_of(colleague)) == {str(person.user): "Zoë Ölmez"}


def test_another_workspace_sees_no_name_unless_the_person_is_in_it_too(
    stack: Stack, people: PostgresPeople
) -> None:
    person, stranger = stack.member(), stack.member()
    people.rename_me(principal_of(person), "Ann")
    assert people.names(principal_of(stranger)) == {}
    with stack.cluster.admin() as conn:
        conn.execute(
            "INSERT INTO nexoro.memberships (user_id, tenant_id, role, status) VALUES (%s, %s, 'viewer', 'active')",
            [person.user, stranger.tenant],
        )
    assert people.names(principal_of(stranger)) == {str(person.user): "Ann"}


def test_a_removed_person_keeps_the_name_in_old_history_but_sees_nothing(
    stack: Stack, people: PostgresPeople
) -> None:
    owner = stack.member()
    person = stack.member(owner.tenant, "member")
    people.rename_me(principal_of(person), "Ben")
    with stack.cluster.admin() as conn:
        conn.execute(
            "UPDATE nexoro.memberships SET status = 'revoked' WHERE user_id = %s", [person.user]
        )
    assert people.names(principal_of(owner)) == {str(person.user): "Ben"}
    for call in (
        lambda: people.names(principal_of(person)),
        lambda: people.rename_me(principal_of(person), "Boss"),
    ):
        with pytest.raises((PermissionDeniedError, InfrastructureUnavailableError)):
            call()
    assert people.names(principal_of(owner)) == {str(person.user): "Ben"}


def test_the_application_cannot_reach_the_column_itself(
    stack: Stack, people: PostgresPeople
) -> None:
    owner = stack.member()
    person = stack.member(owner.tenant, "member")
    people.rename_me(principal_of(person), "Cem")

    def raw(who: Member, sql: str, *params: Any) -> Any:
        return run_in_tenant_transaction(
            stack.engine,
            stack.signer,
            principal_of(who),
            lambda c: c.exec_driver_sql(sql, params).rowcount,
        )

    for sql in (
        "SELECT display_name FROM nexoro.users",
        "UPDATE nexoro.users SET display_name = 'x'",
    ):
        with pytest.raises(InfrastructureUnavailableError):
            raw(owner, sql)
    assert people.names(principal_of(owner)) == {str(person.user): "Cem"}


@pytest.mark.parametrize("bad", ["", " x", "a\nb", "a\u202eb", "a\u200bb", "x" * 61])
def test_the_database_refuses_an_unclean_name(
    stack: Stack, people: PostgresPeople, bad: str
) -> None:
    owner = principal_of(stack.member())
    with pytest.raises(InvalidReferenceError):
        people.rename_me(owner, bad)
    assert people.names(owner) == {}


def test_rollback_refuses_while_a_name_is_stored_and_is_clean_without_one(
    fresh_cluster: Cluster,
) -> None:
    def run(statements: Any) -> None:
        with fresh_cluster.admin() as conn, conn.transaction():
            for s in statements:
                conn.execute(s.sql)

    fresh_cluster.migrate()
    user = uuid4()
    with fresh_cluster.admin() as conn:
        conn.execute("INSERT INTO nexoro.users (id, display_name) VALUES (%s, 'Dan')", [user])
    with pytest.raises(psycopg.errors.RaiseException, match="names are stored"):
        run(downgrade_statements())
    forced = "SELECT relforcerowsecurity FROM pg_class WHERE oid = 'nexoro.users'::regclass"
    with fresh_cluster.admin() as conn:
        conn.execute("UPDATE nexoro.users SET display_name = NULL")
    run(downgrade_statements())
    assert scalar(fresh_cluster, forced, []) is True
    run(upgrade_statements())
    assert scalar(fresh_cluster, forced, []) is True
