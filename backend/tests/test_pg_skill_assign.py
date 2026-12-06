# ruff: noqa: E501, F401, F811, SLF001, S608
"""``ad8_0001`` on a real PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): ``nexoro_admin.assign_skill`` and
``unassign_skill`` give an agent one pinned skill version of its own workspace (and take it away), for active staff only,
and the assigned skill's tools then appear in the agent's assignment read."""

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import DBAPIError

from app.db.tenant_context import SkillAssignment
from app.db.tenant_tx import _SET_CONTEXT, _TXID
from tests.pg_support import Cluster
from tests.test_pg_add_specialist import make, world
from tests.test_pg_add_specialist import run as add_specialist
from tests.test_pg_admin_tenant import Staff as Creator
from tests.test_pg_admin_tenant import count
from tests.test_pg_integration import pg_cluster

pytestmark = pytest.mark.pgreal

DENIED, INVALID, DUPLICATE = "42501", "22023", "23505"
ASSIGN = "SELECT nexoro_admin.assign_skill(%s, %s, %s, %s)"
UNASSIGN = "SELECT nexoro_admin.unassign_skill(%s, %s, %s)"


@dataclass(frozen=True)
class Change(SkillAssignment):
    changes: dict[str, Any] = field(default_factory=dict)

    def claim(self) -> Any:
        return {k: v for k, v in (super().claim() | self.changes).items() if v is not None}


def call(cluster: Cluster, user: UUID, change: SkillAssignment, *, claim: Any = None, args: tuple[Any, ...] | None = None) -> Any:  # fmt: skip
    """The function's result (``ok`` for a removal) or the SQLSTATE of the refusal."""
    engine = cluster.app_engine(pool_size=1)
    sql = UNASSIGN if change.version is None else ASSIGN
    default = (change.tenant_id, change.agent_id, change.skill_id) + (() if change.version is None else (change.version,))  # fmt: skip
    try:
        with engine.begin() as c:
            txid = c.exec_driver_sql(_TXID).scalar_one()
            c.exec_driver_sql(_SET_CONTEXT, (cluster.signer().sign(user, change.tenant_id, int(txid), skill=claim if claim is not None else change),))  # fmt: skip
            result = c.exec_driver_sql(sql, args or default).scalar_one()
        return "ok" if change.version is None else result
    except DBAPIError as error:
        return str(getattr(error.orig, "sqlstate", None))
    finally:
        engine.dispose()


def new_skill(cluster: Cluster, tenant: UUID, *, tools: tuple[str, ...] = ("web.search",), enabled: bool = True, versions: int = 1) -> UUID:  # fmt: skip
    skill = uuid4()
    with cluster.admin() as conn:
        conn.execute("INSERT INTO nexoro.skills (id, tenant_id, name, description, enabled, latest_version) VALUES (%s, %s, 'S', '', %s, %s)", [skill, tenant, enabled, versions])  # fmt: skip
        for v in range(1, versions + 1):
            conn.execute("INSERT INTO nexoro.skill_versions (skill_id, tenant_id, version, instructions, required_tools, input_schema, output_schema) VALUES (%s, %s, %s, 'do it', %s::jsonb, '{}'::jsonb, '{}'::jsonb)", [skill, tenant, v, '[' + ','.join(f'{{"name": "{t}"}}' for t in (tools if v == 1 else ("db.read",))) + ']'])  # fmt: skip
    return skill


def setup(cluster: Cluster) -> tuple[Creator, UUID, UUID]:
    staff, tenant, _ = world(cluster)
    add = make(tenant)
    assert add_specialist(cluster, staff.user, add) == "ok"
    return staff, tenant, add.agent_id


def assigned(cluster: Cluster, agent: UUID) -> list[tuple[UUID, int]]:
    with cluster.admin() as conn:
        return [tuple(r) for r in conn.execute("SELECT skill_id, version FROM nexoro.agent_skills WHERE agent_id = %s", [agent]).fetchall()]  # type: ignore[misc]  # fmt: skip


def audits(cluster: Cluster, function: str, agent: UUID) -> int:
    return count(cluster, "SELECT count(*) FROM nexoro.audit_logs WHERE function = %s AND detail->>'agent_id' = %s::text", function, agent)  # fmt: skip


def test_staff_assign_a_pinned_version_and_see_its_tools_then_remove_it(
    pg_cluster: Cluster,
) -> None:
    staff, tenant, agent = setup(pg_cluster)
    skill = new_skill(pg_cluster, tenant, versions=2)
    assert call(pg_cluster, staff.user, SkillAssignment(tenant, agent, skill, 1)) == [
        {"name": "web.search"}
    ]
    assert (
        assigned(pg_cluster, agent) == [(skill, 1)]
        and audits(pg_cluster, "assign_skill", agent) == 1
    )
    assert (
        call(pg_cluster, staff.user, SkillAssignment(tenant, agent, skill, 2)) == DUPLICATE
    )  # one version per skill
    assert call(pg_cluster, staff.user, SkillAssignment(tenant, agent, skill)) == "ok"
    assert assigned(pg_cluster, agent) == [] and audits(pg_cluster, "unassign_skill", agent) == 1
    assert call(pg_cluster, staff.user, SkillAssignment(tenant, agent, skill, 2)) == [{"name": "db.read"}]  # a newer version after removal  # fmt: skip
    assert assigned(pg_cluster, agent) == [(skill, 2)]


@pytest.mark.parametrize("changes", [{"version": "2"}, {"skill": str(uuid4())}, {"agent": str(uuid4())}, {"tenant": str(uuid4())}, {"purpose": "platform_unassign_skill"}])  # fmt: skip
def test_an_assign_claim_that_differs_from_the_arguments_is_refused(
    pg_cluster: Cluster, changes: dict[str, Any]
) -> None:
    staff, tenant, agent = setup(pg_cluster)
    skill = new_skill(pg_cluster, tenant, versions=2)
    c = SkillAssignment(tenant, agent, skill, 1)
    assert (
        call(pg_cluster, staff.user, c, claim=Change(**{**c.__dict__, "changes": changes}))
        == DENIED
    )
    assert assigned(pg_cluster, agent) == []


def test_a_remove_claim_for_another_skill_or_an_assign_claim_is_refused(
    pg_cluster: Cluster,
) -> None:
    staff, tenant, agent = setup(pg_cluster)
    skill = new_skill(pg_cluster, tenant)
    assert call(pg_cluster, staff.user, SkillAssignment(tenant, agent, skill, 1)) == [
        {"name": "web.search"}
    ]
    remove = SkillAssignment(tenant, agent, skill)
    assert (
        call(pg_cluster, staff.user, remove, claim=SkillAssignment(tenant, agent, uuid4()))
        == DENIED
    )
    assert call(pg_cluster, staff.user, remove, claim=SkillAssignment(tenant, agent, skill, 1)) == DENIED  # an assign claim cannot remove  # fmt: skip
    assert assigned(pg_cluster, agent) == [(skill, 1)]


def test_non_staff_inactive_staff_and_another_workspaces_context_are_refused(
    pg_cluster: Cluster,
) -> None:
    staff, tenant, agent = setup(pg_cluster)
    skill = new_skill(pg_cluster, tenant)
    for who in (Creator(pg_cluster, admin=False), Creator(pg_cluster, active=False)):
        assert call(pg_cluster, who.user, SkillAssignment(tenant, agent, skill, 1)) == DENIED
    _, other, _ = world(pg_cluster)
    c = SkillAssignment(other, agent, skill, 1)
    assert call(pg_cluster, staff.user, c, args=(tenant, agent, skill, 1)) == DENIED
    assert assigned(pg_cluster, agent) == []


def test_the_same_claim_cannot_be_used_twice(pg_cluster: Cluster) -> None:
    staff, tenant, agent = setup(pg_cluster)
    skill = new_skill(pg_cluster, tenant)
    c = SkillAssignment(tenant, agent, skill, 1)
    assert call(pg_cluster, staff.user, c) == [{"name": "web.search"}]
    assert call(pg_cluster, staff.user, c) != [{"name": "web.search"}]
    assert audits(pg_cluster, "assign_skill", agent) == 1


def test_unknown_disabled_retired_and_cross_workspace_targets_are_refused(
    pg_cluster: Cluster,
) -> None:
    staff, tenant, agent = setup(pg_cluster)
    other_staff, other, other_agent = setup(pg_cluster)
    mine, theirs = new_skill(pg_cluster, tenant), new_skill(pg_cluster, other)
    off = new_skill(pg_cluster, tenant, enabled=False)
    for c in (
        SkillAssignment(tenant, agent, uuid4(), 1),  # unknown skill
        SkillAssignment(tenant, agent, mine, 9),  # unknown version
        SkillAssignment(tenant, agent, off, 1),  # disabled skill
        SkillAssignment(tenant, agent, theirs, 1),  # another workspace's skill
        SkillAssignment(tenant, other_agent, mine, 1),  # another workspace's agent
        SkillAssignment(tenant, uuid4(), mine, 1),  # unknown agent
        SkillAssignment(tenant, agent, mine, 0),
    ):
        assert call(pg_cluster, staff.user, c) == INVALID, c
    with pg_cluster.admin() as conn:
        conn.execute("UPDATE nexoro.agents SET lifecycle = 'retired' WHERE id = %s", [agent])
    assert call(pg_cluster, staff.user, SkillAssignment(tenant, agent, mine, 1)) == INVALID
    assert assigned(pg_cluster, agent) == [] and assigned(pg_cluster, other_agent) == []
    assert call(pg_cluster, other_staff.user, SkillAssignment(other, other_agent, theirs)) == INVALID  # nothing to remove  # fmt: skip


def test_the_application_role_cannot_assign_on_its_own(pg_cluster: Cluster) -> None:
    _, tenant, agent = setup(pg_cluster)
    skill = new_skill(pg_cluster, tenant)
    engine = pg_cluster.app_engine(pool_size=1)
    try:
        with pytest.raises(Exception), engine.begin() as c:  # noqa: B017, PT011 - no signed context: refused
            c.exec_driver_sql("INSERT INTO nexoro.agent_skills (tenant_id, agent_id, skill_id, version) VALUES (%s, %s, %s, 1)", (tenant, agent, skill))  # fmt: skip
    finally:
        engine.dispose()
    assert assigned(pg_cluster, agent) == []
