# ruff: noqa: E501, F401, F811, SLF001, S608
"""``ad5_0001`` on a real PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): ``nexoro_admin.create_tenant`` now also
gives the new workspace its Lead Agent, in the same transaction, and nothing else changed about who may create one."""

from typing import Any
from uuid import UUID, uuid4

import pytest

from app.admin.lead_sql import LEAD_DESCRIPTION, LEAD_INSTRUCTIONS, LEAD_NAME
from tests.orchestration_world import LEAD
from tests.pg_support import Cluster
from tests.test_pg_admin_tenant import DENIED, Staff, count
from tests.test_pg_integration import pg_cluster

pytestmark = pytest.mark.pgreal


def agents(cluster: Cluster, tenant: UUID) -> int:
    return count(cluster, "SELECT count(*) FROM nexoro.agents WHERE tenant_id = %s", tenant)


def test_the_default_lead_equals_the_one_the_dev_seed_uses() -> None:
    assert (LEAD_NAME, LEAD_DESCRIPTION, LEAD_INSTRUCTIONS) == LEAD


def test_a_new_workspace_has_one_published_lead_agent_and_the_audit_row_names_it(
    pg_cluster: Cluster,
) -> None:
    staff = Staff(pg_cluster)
    done, tenant, _ = staff.create(limit=100)
    assert done == "created" and agents(pg_cluster, tenant) == 1
    with pg_cluster.admin() as conn:
        row = conn.execute(
            "SELECT id, name, description, instructions, coordinator, enabled FROM nexoro.agents WHERE tenant_id = %s",
            [tenant],
        ).fetchone()
        lead = row[0]
        assert tuple(row[1:]) == (LEAD_NAME, LEAD_DESCRIPTION, LEAD_INSTRUCTIONS, True, True)
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.agent_versions WHERE agent_id = %s AND tenant_id = %s AND version = 1 AND tier = 'worker' AND created_by = %s AND instructions = %s", lead, tenant, staff.user, LEAD_INSTRUCTIONS) == 1  # fmt: skip
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.agent_publications WHERE agent_id = %s AND tenant_id = %s AND version = 1 AND published_by = %s", lead, tenant, staff.user) == 1  # fmt: skip
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.audit_logs WHERE function = 'create_tenant' AND detail->>'tenant_id' = %s::text AND detail->>'lead_agent_id' = %s::text", tenant, lead) == 1  # fmt: skip


def test_a_workspace_created_suspended_still_gets_its_lead(pg_cluster: Cluster) -> None:
    done, tenant, _ = Staff(pg_cluster).create(status="suspended")
    assert done == "created" and agents(pg_cluster, tenant) == 1


def test_a_refused_creation_leaves_no_agent_version_or_publication(pg_cluster: Cluster) -> None:
    staff = Staff(pg_cluster, admin=False)
    done, tenant, _ = staff.create()
    assert done == DENIED
    for table in ("agents", "agent_versions", "agent_publications"):
        assert (
            count(pg_cluster, f"SELECT count(*) FROM nexoro.{table} WHERE tenant_id = %s", tenant)
            == 0
        ), table  # noqa: S608


def test_the_application_role_still_cannot_create_an_agent_through_the_new_rights(
    pg_cluster: Cluster,
) -> None:
    """The rights went to the admin function's role only; a bare insert by the app role in a fresh context is refused."""
    staff = Staff(pg_cluster)
    done, tenant, _ = staff.create()
    assert done == "created"
    engine = pg_cluster.app_engine(pool_size=1)
    try:
        with pytest.raises(Exception), engine.begin() as c:  # noqa: B017, PT011 - no signed context: refused
            c.exec_driver_sql(
                "INSERT INTO nexoro.agents (id, tenant_id, name, instructions, coordinator) VALUES (gen_random_uuid(), %s, 'x', 'y', true)",
                (tenant,),
            )
    finally:
        engine.dispose()
    assert agents(pg_cluster, tenant) == 1
