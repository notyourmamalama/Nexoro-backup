# ruff: noqa: E501, F401, F811, SLF001, S608
"""``dp1_0001`` on a real PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): the worker's service user is enrolled
by staff only and the worker's discovery sees exactly the enrolled clients. Raw SQL as the real application role."""

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import DBAPIError

from app.admin.postgres import PostgresAdminTenantRepository
from app.db.tenant_context import (
    DispatchDiscovery,
    DispatchEnrollment,
    TenantContextSigner,
    TenantCreation,
)
from app.db.tenant_tx import _SET_CONTEXT, _TXID
from app.execution.dispatcher import Target
from app.execution.targets_db import NIL, DatabaseTargetSource
from tests.pg_support import Cluster, rows, scalar
from tests.test_pg_admin_tenant import Staff as TenantStaff
from tests.test_pg_integration import pg_cluster

pytestmark = pytest.mark.pgreal

ENROLL = "SELECT nexoro_admin.enroll_dispatch(%s, %s)"
LIST = "SELECT target_tenant, target_user FROM nexoro_admin.dispatch_targets()"
DENIED, INVALID, DUPLICATE = "42501", "22023", "23505"


@dataclass(frozen=True)
class Enrol(DispatchEnrollment):
    changes: dict[str, Any] = field(default_factory=dict)

    def claim(self) -> Any:
        return {k: v for k, v in (super().claim() | self.changes).items() if v is not None}


def sqlstate(error: DBAPIError) -> str:
    return str(getattr(error.orig, "sqlstate", None))


class Staff(TenantStaff):
    def new_tenant(self) -> UUID:
        status, tenant, _ = self.create()
        assert status == "created"
        return tenant

    def enrol(self, tenant: UUID, service: UUID | None = None, *, claim: Any = None, user: UUID | None = None, context_tenant: UUID | None = None, signer: TenantContextSigner | None = None) -> str:  # fmt: skip
        service = service or uuid4()
        engine = self.cluster.app_engine(pool_size=1)
        try:
            with engine.begin() as c:
                txid = c.exec_driver_sql(_TXID).scalar_one()
                token = (signer or self.cluster.signer()).sign(user or self.user, context_tenant or tenant, int(txid), dispatch=claim if claim is not None else Enrol(tenant, service))  # fmt: skip
                c.exec_driver_sql(_SET_CONTEXT, (token,))
                c.exec_driver_sql(ENROLL, (tenant, service))
            return "ok"
        except DBAPIError as error:
            return sqlstate(error)
        finally:
            engine.dispose()


def discover(
    cluster: Cluster, *, claim: Any = None, tenant: UUID = NIL
) -> list[tuple[Any, ...]] | str:
    engine = cluster.app_engine(pool_size=1)
    try:
        with engine.begin() as c:
            txid = c.exec_driver_sql(_TXID).scalar_one()
            token = cluster.signer().sign(
                NIL, tenant, int(txid), dispatch=claim if claim is not None else DispatchDiscovery()
            )
            c.exec_driver_sql(_SET_CONTEXT, (token,))
            return [tuple(r) for r in c.exec_driver_sql(LIST).all()]
    except DBAPIError as error:
        return sqlstate(error)
    finally:
        engine.dispose()


def count(cluster: Cluster, sql: str, *params: Any) -> int:
    return int(scalar(cluster, sql, list(params)))


def test_staff_enrols_one_member_service_user_with_one_audit_row(pg_cluster: Cluster) -> None:
    staff, service = Staff(pg_cluster), uuid4()
    tenant = staff.new_tenant()
    assert staff.enrol(tenant, service) == "ok"
    assert rows(pg_cluster, "SELECT role, status FROM nexoro.memberships WHERE tenant_id = %s AND user_id = %s", [tenant, service]) == [("member", "active")]  # fmt: skip
    assert rows(pg_cluster, "SELECT service_user_id FROM nexoro.dispatch_targets WHERE tenant_id = %s", [tenant]) == [(service,)]  # fmt: skip
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.audit_logs WHERE function = 'enroll_dispatch' AND admin_user_id = %s", staff.user) == 1  # fmt: skip
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.users WHERE id = %s AND NOT is_platform_admin AND is_active", service) == 1  # fmt: skip


def test_a_repeat_for_the_same_pair_is_quiet_and_another_service_user_is_refused(
    pg_cluster: Cluster,
) -> None:
    staff, service = Staff(pg_cluster), uuid4()
    tenant = staff.new_tenant()
    assert staff.enrol(tenant, service) == "ok"
    assert staff.enrol(tenant, service) == "ok"
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.audit_logs WHERE function = 'enroll_dispatch' AND admin_user_id = %s", staff.user) == 1  # fmt: skip
    assert staff.enrol(tenant, uuid4()) == INVALID
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.memberships WHERE tenant_id = %s AND role = 'member'", tenant) == 1  # fmt: skip


def test_an_existing_account_can_never_become_a_service_user(pg_cluster: Cluster) -> None:
    staff = Staff(pg_cluster)
    owner_tenant, other = staff.new_tenant(), staff.new_tenant()
    with pg_cluster.admin() as conn:
        owner = conn.execute("SELECT user_id FROM nexoro.memberships WHERE tenant_id = %s", [owner_tenant]).fetchone()[0]  # fmt: skip
    for existing in (owner, staff.user):
        assert staff.enrol(other, existing) == DUPLICATE
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.dispatch_targets WHERE tenant_id = %s", other) == 0  # fmt: skip
    # one service user cannot serve two workspaces either
    service = uuid4()
    assert staff.enrol(other, service) == "ok"
    assert staff.enrol(owner_tenant, service) == DUPLICATE


def test_only_an_active_staff_user_with_a_matching_signed_claim_may_enrol(
    pg_cluster: Cluster,
) -> None:
    staff = Staff(pg_cluster)
    tenant, service = staff.new_tenant(), uuid4()
    for who in (Staff(pg_cluster, admin=False), Staff(pg_cluster, active=False)):
        assert who.enrol(tenant, service) == DENIED
    assert (
        staff.enrol(tenant, service, context_tenant=uuid4()) == DENIED
    )  # the context names another workspace
    assert (
        staff.enrol(tenant, service, claim=Enrol(tenant, uuid4())) == DENIED
    )  # signed for another service user
    assert staff.enrol(tenant, service, claim=Enrol(uuid4(), service)) == DENIED
    for gone in ("purpose", "nonce", "v"):
        assert (
            staff.enrol(tenant, service, claim=Enrol(tenant, service, changes={gone: None}))
            == DENIED
        )
    assert staff.enrol(tenant, service, claim=Enrol(tenant, service, changes={"purpose": "platform_create_tenant"})) == DENIED  # fmt: skip
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.dispatch_targets WHERE tenant_id = %s", tenant) == 0  # fmt: skip
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.users WHERE id = %s", service) == 0


def test_a_nonce_is_used_once(pg_cluster: Cluster) -> None:
    staff = Staff(pg_cluster)
    first, second, s1, s2 = staff.new_tenant(), staff.new_tenant(), uuid4(), uuid4()
    nonce = uuid4()
    assert staff.enrol(first, s1, claim=Enrol(first, s1, nonce=nonce)) == "ok"
    assert staff.enrol(second, s2, claim=Enrol(second, s2, nonce=nonce)) == DUPLICATE


def test_enrolling_a_workspace_that_does_not_exist_is_refused_and_leaves_nothing(
    pg_cluster: Cluster,
) -> None:
    staff, tenant, service = Staff(pg_cluster), uuid4(), uuid4()
    assert staff.enrol(tenant, service) not in ("ok", DENIED)
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.users WHERE id = %s", service) == 0


def test_discovery_lists_exactly_the_enrolled_clients(pg_cluster: Cluster) -> None:
    staff, service = Staff(pg_cluster), uuid4()
    enrolled, plain = staff.new_tenant(), staff.new_tenant()
    assert staff.enrol(enrolled, service) == "ok"
    found = discover(pg_cluster)
    assert isinstance(found, list) and (enrolled, service) in found
    assert all(t != plain for t, _ in found)
    source = DatabaseTargetSource(pg_cluster.app_engine(pool_size=1), pg_cluster.signer())
    assert Target(enrolled, service) in source.targets()


def test_discovery_refuses_a_context_that_is_not_a_discovery(pg_cluster: Cluster) -> None:
    staff = Staff(pg_cluster)
    tenant = staff.new_tenant()
    assert (
        discover(pg_cluster, tenant=tenant) == DENIED
    )  # a workspace context is not the global one
    assert discover(pg_cluster, claim=DispatchEnrollment(NIL, uuid4())) == DENIED  # another purpose
    engine = pg_cluster.app_engine(pool_size=1)
    try:
        with engine.begin() as c, pytest.raises(DBAPIError) as refused:
            c.exec_driver_sql(LIST)  # no context at all
        assert sqlstate(refused.value) == DENIED
    finally:
        engine.dispose()


def test_the_application_role_cannot_touch_the_table_or_forge_a_membership(
    pg_cluster: Cluster,
) -> None:
    engine = pg_cluster.app_engine(pool_size=1)
    try:
        for sql in ("SELECT * FROM nexoro.dispatch_targets", f"INSERT INTO nexoro.dispatch_targets (tenant_id, service_user_id) VALUES ('{uuid4()}', '{uuid4()}')"):  # fmt: skip
            with engine.begin() as c, pytest.raises(DBAPIError):
                c.exec_driver_sql(sql)
    finally:
        engine.dispose()


def test_the_repository_enrols_and_a_second_enrolment_is_refused(pg_cluster: Cluster) -> None:
    from app.skills.errors import InvalidReferenceError

    staff = Staff(pg_cluster)
    tenant = staff.new_tenant()
    repo = PostgresAdminTenantRepository(pg_cluster.app_engine(pool_size=1), pg_cluster.signer())
    service = repo.enroll_dispatch(staff.user, tenant)
    assert (tenant, service) in discover(pg_cluster)  # type: ignore[operator]
    with pytest.raises(InvalidReferenceError):
        repo.enroll_dispatch(staff.user, tenant)
