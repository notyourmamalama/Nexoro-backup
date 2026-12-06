# ruff: noqa: E501, F401, F811, SLF001, S608
"""``ad6_0001`` on a real PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): ``nexoro_admin.add_specialist``
adds one published specialist that reports to the workspace's single Lead, atomically, for active staff only."""

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import DBAPIError

from app.db.tenant_context import SpecialistAdd, TenantContextSigner
from app.db.tenant_tx import _SET_CONTEXT, _TXID
from tests.pg_support import Cluster
from tests.test_pg_admin_tenant import Staff as Creator
from tests.test_pg_admin_tenant import count
from tests.test_pg_integration import pg_cluster

pytestmark = pytest.mark.pgreal

CALL = "SELECT nexoro_admin.add_specialist(%s, %s, %s, %s, %s, %s, %s)"
DENIED, INVALID = "42501", "22023"


@dataclass(frozen=True)
class Add(SpecialistAdd):
    changes: dict[str, Any] = field(default_factory=dict)

    def claim(self) -> Any:
        return {k: v for k, v in (super().claim() | self.changes).items() if v is not None}


def make(tenant: UUID, **given: Any) -> SpecialistAdd:
    base: dict[str, Any] = dict(tenant_id=tenant, agent_id=uuid4(), name="Researcher", description="Finds facts", instructions="Look things up.", tier="worker", role="research")  # fmt: skip
    return SpecialistAdd(**(base | given))


def run(cluster: Cluster, user: UUID, add: SpecialistAdd, *, claim: Any = None, args: tuple[Any, ...] | None = None, signer: TenantContextSigner | None = None) -> str:  # fmt: skip
    """``ok`` or the SQLSTATE of the refusal."""
    engine = cluster.app_engine(pool_size=1)
    try:
        with engine.begin() as c:
            txid = c.exec_driver_sql(_TXID).scalar_one()
            token = (signer or cluster.signer()).sign(user, add.tenant_id, int(txid), specialist=claim if claim is not None else add)  # fmt: skip
            c.exec_driver_sql(_SET_CONTEXT, (token,))
            c.exec_driver_sql(CALL, args or (add.tenant_id, add.agent_id, add.name, add.description, add.instructions, add.tier, add.role))  # fmt: skip
        return "ok"
    except DBAPIError as error:
        return str(getattr(error.orig, "sqlstate", None))
    finally:
        engine.dispose()


def world(cluster: Cluster) -> tuple[Creator, UUID, UUID]:
    staff = Creator(cluster)
    done, tenant, _ = staff.create()
    assert done == "created"
    lead = count(cluster, "SELECT 0")  # placeholder keeps count import used
    with cluster.admin() as conn:
        lead = conn.execute("SELECT id FROM nexoro.agents WHERE tenant_id = %s AND coordinator", [tenant]).fetchone()[0]  # fmt: skip
    return staff, tenant, lead


def n(cluster: Cluster, table: str, agent: UUID) -> int:
    return count(cluster, f"SELECT count(*) FROM nexoro.{table} WHERE agent_id = %s", agent)


def test_a_specialist_is_a_published_child_of_the_lead_with_one_audit_row(
    pg_cluster: Cluster,
) -> None:
    staff, tenant, lead = world(pg_cluster)
    add = make(tenant, tier="boss")
    assert run(pg_cluster, staff.user, add) == "ok"
    with pg_cluster.admin() as conn:
        row = conn.execute("SELECT name, description, instructions, role, coordinator, enabled, parent_agent_id FROM nexoro.agents WHERE id = %s AND tenant_id = %s", [add.agent_id, tenant]).fetchone()  # fmt: skip
    assert tuple(row) == (
        "Researcher",
        "Finds facts",
        "Look things up.",
        "research",
        False,
        True,
        lead,
    )
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.agent_versions WHERE agent_id = %s AND version = 1 AND tier = 'boss' AND created_by = %s", add.agent_id, staff.user) == 1  # fmt: skip
    assert n(pg_cluster, "agent_publications", add.agent_id) == 1
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.audit_logs WHERE function = 'add_specialist' AND admin_user_id = %s AND detail->>'agent_id' = %s::text AND detail->>'parent_agent_id' = %s::text", staff.user, add.agent_id, lead) == 1  # fmt: skip
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.agents WHERE tenant_id = %s", tenant) == 2


@pytest.mark.parametrize("changes", [{"name": "Other"}, {"tier": "nano"}, {"role": "x"}, {"agent": str(uuid4())}, {"tenant": str(uuid4())}, {"description_sha256": "0" * 64}, {"instructions_sha256": "0" * 64}, {"purpose": "platform_set_agent_stop"}])  # fmt: skip
def test_a_claim_that_differs_from_the_arguments_is_refused(
    pg_cluster: Cluster, changes: dict[str, Any]
) -> None:
    staff, tenant, _ = world(pg_cluster)
    add = make(tenant)
    forged = Add(**{**add.__dict__, "changes": changes})
    assert run(pg_cluster, staff.user, add, claim=forged) == DENIED
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.agents WHERE tenant_id = %s", tenant) == 1


def test_non_staff_and_inactive_staff_are_refused(pg_cluster: Cluster) -> None:
    _, tenant, _ = world(pg_cluster)
    for who in (Creator(pg_cluster, admin=False), Creator(pg_cluster, active=False)):
        assert run(pg_cluster, who.user, make(tenant)) == DENIED
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.agents WHERE tenant_id = %s", tenant) == 1


def test_a_context_for_another_workspace_is_refused(pg_cluster: Cluster) -> None:
    staff, tenant, _ = world(pg_cluster)
    _, other, _ = world(pg_cluster)
    add = make(tenant)
    assert run(pg_cluster, staff.user, add, args=(other, add.agent_id, add.name, add.description, add.instructions, add.tier, add.role)) == DENIED  # fmt: skip


def test_the_same_claim_cannot_be_used_twice(pg_cluster: Cluster) -> None:
    staff, tenant, _ = world(pg_cluster)
    add = make(tenant)
    assert run(pg_cluster, staff.user, add) == "ok"
    again = run(pg_cluster, staff.user, add)
    assert again != "ok" and count(pg_cluster, "SELECT count(*) FROM nexoro.agents WHERE tenant_id = %s", tenant) == 2  # fmt: skip


@pytest.mark.parametrize("changes", [{"name": ""}, {"name": "x" * 101}, {"instructions": ""}, {"instructions": "x" * 8001}, {"description": "x" * 1001}, {"tier": "huge"}, {"role": "x" * 101}])  # fmt: skip
def test_invalid_details_are_refused_and_leave_nothing(
    pg_cluster: Cluster, changes: dict[str, Any]
) -> None:
    staff, tenant, _ = world(pg_cluster)
    add = make(tenant, **changes)
    assert run(pg_cluster, staff.user, add) == INVALID
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.agents WHERE tenant_id = %s", tenant) == 1
    assert n(pg_cluster, "agent_versions", add.agent_id) == 0 and n(pg_cluster, "agent_publications", add.agent_id) == 0  # fmt: skip


def test_a_workspace_without_a_single_active_lead_is_refused(pg_cluster: Cluster) -> None:
    staff, tenant, lead = world(pg_cluster)
    with pg_cluster.admin() as conn:
        conn.execute("UPDATE nexoro.agents SET lifecycle = 'retired' WHERE id = %s", [lead])
    assert run(pg_cluster, staff.user, make(tenant)) == INVALID
    with pg_cluster.admin() as conn:
        conn.execute("UPDATE nexoro.agents SET lifecycle = 'active' WHERE id = %s", [lead])
        conn.execute("INSERT INTO nexoro.agents (id, tenant_id, name, instructions, coordinator, enabled) VALUES (gen_random_uuid(), %s, 'Second', 'y', true, true)", [tenant])  # fmt: skip
    assert run(pg_cluster, staff.user, make(tenant)) == INVALID


def test_the_application_role_cannot_insert_a_specialist_on_its_own(pg_cluster: Cluster) -> None:
    _, tenant, lead = world(pg_cluster)
    engine = pg_cluster.app_engine(pool_size=1)
    try:
        with pytest.raises(Exception), engine.begin() as c:  # noqa: B017, PT011 - no signed context: refused
            c.exec_driver_sql("INSERT INTO nexoro.agents (id, tenant_id, name, instructions, coordinator, parent_agent_id) VALUES (gen_random_uuid(), %s, 'x', 'y', false, %s)", (tenant, lead))  # fmt: skip
    finally:
        engine.dispose()
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.agents WHERE tenant_id = %s", tenant) == 1
