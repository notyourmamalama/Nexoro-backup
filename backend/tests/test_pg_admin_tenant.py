# ruff: noqa: E501, F401, F811, SLF001, S608
"""``ad1_0001`` on a real PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): ``nexoro_admin.create_tenant`` is the
only way the application role creates a workspace, and the DATABASE decides who may. Raw SQL as the real application
role, in a signed context whose tenant is the NEW workspace."""

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import DBAPIError

from app.db.principal_context import ContextKey
from app.db.tenant_context import TenantContextSigner, TenantCreation
from app.db.tenant_tx import _SET_CONTEXT, _TXID
from tests.pg_support import Cluster
from tests.test_pg_integration import pg_cluster

pytestmark = pytest.mark.pgreal

CALL = "SELECT nexoro_admin.create_tenant(%s, %s, %s, %s)"
DENIED, INVALID, DUPLICATE, CHECK = "42501", "22023", "23505", "23514"


@dataclass(frozen=True)
class Claim(TenantCreation):
    """A creation claim signed by the real key, with fields changed or removed (None) after the fact."""

    changes: dict[str, Any] = field(default_factory=dict)

    def claim(self) -> Any:
        return {k: v for k, v in (super().claim() | self.changes).items() if k == "token_limit" or v is not None}  # fmt: skip


def state(error: DBAPIError) -> str:
    return str(getattr(error.orig, "sqlstate", None))


class Staff:
    def __init__(self, cluster: Cluster, *, admin: bool = True, active: bool = True) -> None:
        self.cluster, self.user = cluster, uuid4()
        with cluster.admin() as conn:
            conn.execute("INSERT INTO nexoro.users (id, is_active, is_platform_admin) VALUES (%s, %s, %s)", [self.user, active, admin])  # fmt: skip

    def run(self, creation: TenantCreation | None, *args: Any, user: UUID | None = None, signer: TenantContextSigner | None = None, tenant: UUID | None = None) -> str:  # fmt: skip
        """``created`` or the SQLSTATE of the refusal."""
        engine = self.cluster.app_engine(pool_size=1)
        try:
            with engine.begin() as c:
                txid = c.exec_driver_sql(_TXID).scalar_one()
                token = (signer or self.cluster.signer()).sign(user or self.user, tenant or (creation.tenant_id if creation else uuid4()), int(txid), creation=creation)  # fmt: skip
                c.exec_driver_sql(_SET_CONTEXT, (token,))
                c.exec_driver_sql(CALL, args)
            return "created"
        except DBAPIError as error:
            return state(error)
        finally:
            engine.dispose()

    def create(self, owner: UUID | None = None, status: str = "active", limit: int | None = None, **changes: Any) -> tuple[str, UUID, UUID]:  # fmt: skip
        tenant, owner = uuid4(), owner or uuid4()
        claim = Claim(tenant, owner, status, limit, changes=changes)
        return self.run(claim, tenant, owner, status, limit), tenant, owner


def count(cluster: Cluster, sql: str, *params: Any) -> int:
    with cluster.admin() as conn:
        return int(conn.execute(sql, list(params)).fetchone()[0])


def nothing_left(cluster: Cluster, tenant: UUID) -> bool:
    return all(count(cluster, f"SELECT count(*) FROM {t} WHERE {col} = %s", tenant) == 0 for t, col in (("nexoro.tenants", "id"), ("nexoro.memberships", "tenant_id"), ("nexoro.token_budgets", "tenant_id")))  # fmt: skip


def test_staff_creates_a_workspace_with_its_owner_status_limit_and_one_audit_row(
    pg_cluster: Cluster,
) -> None:
    staff = Staff(pg_cluster)
    done, tenant, owner = staff.create(status="suspended", limit=5000)
    assert done == "created"
    assert (
        count(
            pg_cluster,
            "SELECT count(*) FROM nexoro.tenants WHERE id = %s AND status = 'suspended'",
            tenant,
        )
        == 1
    )
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.memberships WHERE tenant_id = %s AND user_id = %s AND role = 'owner' AND status = 'active'", tenant, owner) == 1  # fmt: skip
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.token_budgets WHERE tenant_id = %s AND scope = 'tenant' AND token_limit = 5000 AND created_by = %s", tenant, staff.user) == 1  # fmt: skip
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.audit_logs WHERE admin_user_id = %s AND function = 'create_tenant' AND detail->>'tenant_id' = %s::text", staff.user, tenant) == 1  # fmt: skip
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.memberships WHERE user_id = %s", staff.user) == 0  # the context gave staff no workspace  # fmt: skip
    again, _, _ = staff.create(
        owner=owner
    )  # an owner who already exists in another workspace is reused
    assert (
        again == "created"
        and count(pg_cluster, "SELECT count(*) FROM nexoro.users WHERE id = %s", owner) == 1
    )


def test_no_limit_means_no_budget_row_and_an_existing_user_is_not_changed(
    pg_cluster: Cluster,
) -> None:
    staff = Staff(pg_cluster)
    done, tenant, _ = staff.create()
    assert done == "created" and count(pg_cluster, "SELECT count(*) FROM nexoro.token_budgets WHERE tenant_id = %s", tenant) == 0  # fmt: skip
    with pg_cluster.admin() as conn:
        conn.execute(
            "INSERT INTO nexoro.users (id, is_active) VALUES (%s, false)", [(known := uuid4())]
        )
    assert staff.create(owner=known)[0] == "created"
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.users WHERE id = %s AND NOT is_active AND NOT is_platform_admin", known) == 1  # fmt: skip


def test_only_an_active_platform_admin_may_and_nothing_is_left_when_refused(
    pg_cluster: Cluster,
) -> None:
    for who in (Staff(pg_cluster, admin=False), Staff(pg_cluster, active=False)):
        done, tenant, _ = who.create()
        assert done == DENIED and nothing_left(pg_cluster, tenant)
    stranger = uuid4()  # no such user at all
    tenant, owner = uuid4(), uuid4()
    assert Staff(pg_cluster).run(TenantCreation(tenant, owner, "active", None), tenant, owner, "active", None, user=stranger) == DENIED  # fmt: skip
    assert nothing_left(pg_cluster, tenant)


def test_the_signed_authorisation_must_name_exactly_what_is_asked(pg_cluster: Cluster) -> None:
    staff = Staff(pg_cluster)
    tenant, owner = uuid4(), uuid4()
    good = TenantCreation(tenant, owner, "active", 100)
    asked = (tenant, owner, "active", 100)
    assert staff.run(None, *asked) == DENIED  # no claim at all
    assert staff.run(good, uuid4(), owner, "active", 100, tenant=tenant) == DENIED  # another tenant
    assert staff.run(good, tenant, uuid4(), "active", 100) == DENIED  # another owner
    assert staff.run(good, tenant, owner, "suspended", 100) == DENIED  # another status
    assert staff.run(good, tenant, owner, "active", 200) == DENIED  # another limit
    assert staff.run(good, tenant, owner, "active", None) == DENIED  # the limit removed
    for changes in (
        {"v": 2},
        {"purpose": "gmail_reconnect_move"},
        {"nonce": None},
        {"owner": str(uuid4())},
    ):
        assert staff.run(Claim(tenant, owner, "active", 100, changes=changes), *asked) == DENIED, (
            changes
        )
    assert (
        staff.run(good, *asked, tenant=uuid4()) == DENIED
    )  # the context names another workspace than the call
    assert nothing_left(pg_cluster, tenant)
    assert staff.run(good, *asked) == "created"


def test_a_forged_or_foreign_context_is_refused(pg_cluster: Cluster) -> None:
    staff = Staff(pg_cluster)
    forged = TenantContextSigner(ContextKey("kid-that-does-not-exist", b"x" * 32))
    tenant, owner = uuid4(), uuid4()
    creation = TenantCreation(tenant, owner, "active", None)
    assert staff.run(creation, tenant, owner, "active", None, signer=forged) == DENIED
    wrong_secret = TenantContextSigner(ContextKey(pg_cluster.signer()._key.kid, b"y" * 32))  # noqa: SLF001
    assert staff.run(creation, tenant, owner, "active", None, signer=wrong_secret) == DENIED
    assert nothing_left(pg_cluster, tenant)


def test_invalid_details_and_a_reused_authorisation_are_refused_whole(pg_cluster: Cluster) -> None:
    staff = Staff(pg_cluster)
    assert staff.create(status="deleted")[0] == INVALID
    done, tenant, _ = staff.create(limit=0)
    assert done == INVALID and nothing_left(pg_cluster, tenant)
    done, tenant, _ = staff.create(
        limit=10**18
    )  # above the budget table's own ceiling: its check refuses, nothing stays
    assert done == CHECK and nothing_left(pg_cluster, tenant)
    first, tenant, owner = staff.create()
    assert first == "created"
    assert (
        staff.run(TenantCreation(tenant, owner, "active", None), tenant, owner, "active", None)
        == DUPLICATE
    )  # the same workspace twice
    nonce = uuid4()
    one, two = uuid4(), uuid4()
    assert (
        staff.run(TenantCreation(one, owner, "active", None, nonce), one, owner, "active", None)
        == "created"
    )
    assert (
        staff.run(TenantCreation(two, owner, "active", None, nonce), two, owner, "active", None)
        == DUPLICATE
    )  # one authorisation, once
    assert nothing_left(pg_cluster, two)


def test_the_application_role_cannot_create_or_audit_on_its_own(pg_cluster: Cluster) -> None:
    staff = Staff(pg_cluster)
    for sql in (
        "INSERT INTO nexoro.tenants (id) VALUES (gen_random_uuid())",
        "INSERT INTO nexoro.audit_logs (admin_user_id, function, detail, nonce) VALUES (gen_random_uuid(), 'x', '{}', gen_random_uuid())",
        "SELECT count(*) FROM nexoro.audit_logs",
        "UPDATE nexoro.audit_logs SET function = 'y'",
        "DELETE FROM nexoro.audit_logs",
    ):
        engine = pg_cluster.app_engine(pool_size=1)
        try:
            with pytest.raises(DBAPIError) as refused, engine.begin() as c:
                c.exec_driver_sql(sql)
            assert state(refused.value) == DENIED, sql
        finally:
            engine.dispose()
    assert staff.create()[0] == "created"
