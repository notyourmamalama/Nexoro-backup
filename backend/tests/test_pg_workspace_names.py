# ruff: noqa: E501, F811
"""``wn1_0001`` on a real PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): a workspace's name and the staff list
of every client."""

from dataclasses import replace
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from app.admin.name_sql import downgrade_statements, upgrade_statements
from app.admin.postgres import NIL_TENANT, PostgresAdminTenantRepository
from app.core.security.contracts import PermissionDeniedError, TenantRole
from app.core.security.infrastructure import InfrastructureUnavailableError
from app.db.tenant_context import TenantListRead, WorkspaceNameChange
from app.db.tenant_tx import run_in_tenant_transaction
from app.skills.errors import InvalidReferenceError
from app.workspace_names import PostgresWorkspaceNames
from tests.pg_support import Cluster, principal_of, scalar
from tests.test_pg_admin_tenant import Staff
from tests.test_pg_integration import (  # noqa: F401
    Stack,
    fresh_cluster,
    pg_cluster,
    stack,
)

pytestmark = pytest.mark.pgreal
SET = "SELECT nexoro_admin.set_workspace_name(%s, %s)"
LIST = "SELECT nexoro_admin.list_tenants(%s, %s, %s, %s)"


class Rig:
    def __init__(self, stack: Stack) -> None:
        self.stack = stack
        self.staff = Staff(stack.cluster)
        self.repo = PostgresAdminTenantRepository(stack.engine, stack.signer)
        self.names = PostgresWorkspaceNames(stack.engine, stack.signer)

    def scalar(self, sql: str, *params: Any) -> Any:
        return scalar(self.stack.cluster, sql, list(params))

    def row(self, tenant: UUID) -> dict[str, Any] | None:
        found = self.repo.list_tenants(self.staff.user, None, tenant, 50, 0)["tenants"]
        return found[0] if found else None


@pytest.fixture
def rig(stack: Stack) -> Rig:
    return Rig(stack)


def test_an_owner_names_the_workspace_and_everyone_in_it_sees_the_newest_name(rig: Rig) -> None:
    owner = rig.stack.member(role="owner")
    viewer = rig.stack.member(tenant=owner.tenant, role="viewer")
    assert rig.names.read(principal_of(owner)) is None
    rig.names.rename(principal_of(owner), "Müller & Söhne")
    rig.names.rename(principal_of(owner), "Müller GmbH")
    rig.names.rename(principal_of(owner), "Müller GmbH")  # the same again adds nothing
    assert rig.names.read(principal_of(viewer)) == "Müller GmbH"
    kept = "SELECT count(*) FROM nexoro.workspace_names WHERE tenant_id = %s AND set_by = %s"
    assert rig.scalar(kept, owner.tenant, owner.user) == 2


@pytest.mark.parametrize("role", ["member", "viewer"])
def test_only_an_owner_can_name_it_whatever_the_application_believes(rig: Rig, role: str) -> None:
    person = principal_of(rig.stack.member(role=role))
    with pytest.raises(PermissionDeniedError):
        rig.names.rename(person, "Mine")
    # the database does not trust the role the application passes
    claimed = replace(person, tenant=replace(person.tenant, role=TenantRole.OWNER))
    with pytest.raises(InfrastructureUnavailableError):
        rig.names.rename(claimed, "Mine")
    assert rig.names.read(person) is None


def test_another_client_can_neither_read_nor_write_it_and_history_cannot_be_changed(
    rig: Rig,
) -> None:
    one, two = rig.stack.member(role="owner"), rig.stack.member(role="owner")
    rig.names.rename(principal_of(one), "One")
    assert rig.names.read(principal_of(two)) is None

    def as_two(sql: str, *params: Any) -> Any:
        return run_in_tenant_transaction(
            rig.stack.engine,
            rig.stack.signer,
            principal_of(two),
            lambda c: c.exec_driver_sql(sql, params).rowcount,
        )

    seen = "SELECT name FROM nexoro.workspace_names"
    assert as_two(seen) == 0
    with pytest.raises(InfrastructureUnavailableError):
        as_two(
            "INSERT INTO nexoro.workspace_names (tenant_id, name, set_by) VALUES (%s, 'x', %s)",
            one.tenant,
            two.user,
        )
    for sql in (
        "UPDATE nexoro.workspace_names SET name = 'x'",
        "DELETE FROM nexoro.workspace_names",
    ):
        with pytest.raises(InfrastructureUnavailableError):
            as_two(sql)
    assert rig.names.read(principal_of(one)) == "One"


@pytest.mark.parametrize(
    "bad", ["", " x", "x ", "a\nb", "a\x7fb", "a\u202eb", "a\u200bb", "a\ufeffb", "x" * 81]
)
def test_the_database_refuses_an_unclean_name(rig: Rig, bad: str) -> None:
    owner = rig.stack.member()
    with pytest.raises(InvalidReferenceError):
        rig.repo.set_name(rig.staff.user, owner.tenant, bad)
    with pytest.raises(psycopg.errors.CheckViolation), rig.stack.cluster.admin() as conn:
        conn.execute(
            "INSERT INTO nexoro.workspace_names (tenant_id, name, set_by) VALUES (%s, %s, %s)",
            [owner.tenant, bad, owner.user],
        )


def test_staff_name_a_client_and_the_change_is_audited(rig: Rig) -> None:
    owner = rig.stack.member(role="owner")
    rig.names.rename(principal_of(owner), "Old")
    rig.repo.set_name(rig.staff.user, owner.tenant, "नमस्ते 株式会社 👩‍💻")
    assert rig.names.read(principal_of(owner)) == "नमस्ते 株式会社 👩‍💻"
    change = rig.scalar(
        "SELECT detail FROM nexoro.audit_logs WHERE function = 'set_workspace_name' AND detail ->> 'tenant_id' = %s",
        str(owner.tenant),
    )
    assert (change["from"], change["to"]) == ("Old", "नमस्ते 株式会社 👩‍💻")
    with pytest.raises(InvalidReferenceError):
        rig.repo.set_name(rig.staff.user, uuid4(), "Nobody")


def test_staff_list_every_client_with_its_name_state_and_date(rig: Rig) -> None:
    first, second = rig.stack.member(), rig.stack.member()
    rig.repo.set_name(rig.staff.user, second.tenant, "Second")
    rig.repo.set_status(rig.staff.user, second.tenant, "suspended", "test")
    everyone = rig.repo.list_tenants(rig.staff.user, None, None, 100, 0)
    total = rig.scalar("SELECT count(*) FROM nexoro.tenants")
    assert everyone["active"] + everyone["suspended"] == total
    dates = [t["created_at"] for t in everyone["tenants"]]
    assert dates == sorted(dates, reverse=True) and len(dates) == min(total, 100)
    found = rig.row(second.tenant)
    assert found is not None and set(found) == {"id", "name", "status", "created_at"}
    assert (found["name"], found["status"]) == ("Second", "suspended")
    unnamed = rig.row(first.tenant)
    assert unnamed is not None and unnamed["name"] is None
    assert rig.row(uuid4()) is None
    closed = rig.repo.list_tenants(rig.staff.user, "suspended", None, 100, 0)["tenants"]
    assert {t["status"] for t in closed} == {"suspended"}
    page = [
        rig.repo.list_tenants(rig.staff.user, None, None, 1, n)["tenants"][0]["id"] for n in (0, 1)
    ]
    assert page == [t["id"] for t in everyone["tenants"][:2]]
    reads = "SELECT count(*) FROM nexoro.audit_logs WHERE function = 'list_tenants' AND admin_user_id = %s"
    assert rig.scalar(reads, rig.staff.user) == 7


def test_only_an_active_platform_admin_may_name_or_list(rig: Rig) -> None:
    owner = rig.stack.member(role="owner")
    for who in (
        owner.user,
        Staff(rig.stack.cluster, admin=False).user,
        Staff(rig.stack.cluster, active=False).user,
        uuid4(),
    ):
        with pytest.raises(PermissionDeniedError):
            rig.repo.set_name(who, owner.tenant, "Mine")
        with pytest.raises(PermissionDeniedError):
            rig.repo.list_tenants(who, None, None, 50, 0)
    assert rig.names.read(principal_of(owner)) is None


@pytest.mark.parametrize("limit,offset", [(0, 0), (101, 0), (1, -1)])
def test_a_page_has_bounds(rig: Rig, limit: int, offset: int) -> None:
    with pytest.raises(InvalidReferenceError):
        rig.repo.list_tenants(rig.staff.user, None, None, limit, offset)


def test_the_signed_claim_names_exactly_what_is_asked_and_works_once(rig: Rig) -> None:
    tenant, other = rig.stack.member().tenant, rig.stack.member().tenant

    def call(scope: UUID, sql: str, args: tuple[Any, ...], **claim: Any) -> None:
        rig.repo._signed(rig.staff.user, scope, sql, args, **claim)

    change = WorkspaceNameChange(tenant, "Good")
    page = TenantListRead(None, None, 10, 0)
    for scope, sql, args, claim in (
        (tenant, SET, (tenant, "Good"), {}),
        (tenant, SET, (tenant, "Evil"), {"workspace": change}),
        (other, SET, (other, "Good"), {"workspace": change}),
        (NIL_TENANT, SET, (tenant, "Good"), {"workspace": change}),
        (tenant, SET, (tenant, "Good"), {"workspace": page}),
        (NIL_TENANT, LIST, (None, None, 10, 0), {}),
        (NIL_TENANT, LIST, (None, None, 11, 0), {"workspace": page}),
        (NIL_TENANT, LIST, (None, None, 10, 1), {"workspace": page}),
        (NIL_TENANT, LIST, ("active", None, 10, 0), {"workspace": page}),
        (NIL_TENANT, LIST, (None, tenant, 10, 0), {"workspace": page}),
        (tenant, LIST, (None, None, 10, 0), {"workspace": page}),
    ):
        with pytest.raises(PermissionDeniedError):
            call(scope, sql, args, **claim)
    call(tenant, SET, (tenant, "Good"), workspace=change)
    with pytest.raises(Exception):  # noqa: B017 - the one-use number was spent
        call(tenant, SET, (tenant, "Good"), workspace=change)
    call(NIL_TENANT, LIST, (None, None, 10, 0), workspace=page)
    with pytest.raises(Exception):  # noqa: B017
        call(NIL_TENANT, LIST, (None, None, 10, 0), workspace=page)


def test_the_change_can_be_undone_only_while_no_name_is_stored(fresh_cluster: Cluster) -> None:
    fresh_cluster.migrate()
    fresh_cluster.add_signing_key()

    def run(statements: list[Any]) -> None:
        with fresh_cluster.admin() as conn, conn.transaction():
            for statement in statements:
                conn.execute(statement.sql)

    run(downgrade_statements())
    run(upgrade_statements())
    rig = Rig(Stack(fresh_cluster))
    rig.repo.set_name(rig.staff.user, rig.stack.member().tenant, "Kept")
    with pytest.raises(Exception, match="wn1 rollback refused"):
        run(downgrade_statements())
    with fresh_cluster.admin() as conn:
        conn.execute("DELETE FROM nexoro.workspace_names")
    run(downgrade_statements())
