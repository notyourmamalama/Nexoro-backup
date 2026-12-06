# ruff: noqa: E501, F401, F811, SLF001, S608
"""``ad7_0001`` on a real PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): ``nexoro_admin.configure_agent``
publishes a new immutable version of one agent and sets or clears its per-agent token limit, atomically, for active
staff only."""

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import DBAPIError

from app.db.tenant_context import AgentConfigure, TenantContextSigner
from app.db.tenant_tx import _SET_CONTEXT, _TXID
from tests.pg_support import Cluster
from tests.test_pg_add_specialist import make, world
from tests.test_pg_add_specialist import run as add_specialist
from tests.test_pg_admin_tenant import Staff as Creator
from tests.test_pg_admin_tenant import count
from tests.test_pg_integration import pg_cluster

pytestmark = pytest.mark.pgreal

CALL = "SELECT nexoro_admin.configure_agent(%s, %s, %s, %s, %s, %s)"
DENIED, INVALID = "42501", "22023"


@dataclass(frozen=True)
class Change(AgentConfigure):
    changes: dict[str, Any] = field(default_factory=dict)

    def claim(self) -> Any:
        return {k: v for k, v in (super().claim() | self.changes).items() if v is not None}


def conf(tenant: UUID, agent: UUID, **given: Any) -> AgentConfigure:
    base: dict[str, Any] = dict(tenant_id=tenant, agent_id=agent, instructions="Be precise.", tier="boss", limit_mode="keep", token_limit=None)  # fmt: skip
    return AgentConfigure(**(base | given))


def run(cluster: Cluster, user: UUID, c: AgentConfigure, *, claim: Any = None, args: tuple[Any, ...] | None = None) -> Any:  # fmt: skip
    """The new version number, or the SQLSTATE of the refusal."""
    engine = cluster.app_engine(pool_size=1)
    try:
        with engine.begin() as conn:
            txid = conn.exec_driver_sql(_TXID).scalar_one()
            token = cluster.signer().sign(user, c.tenant_id, int(txid), configure=claim if claim is not None else c)  # fmt: skip
            conn.exec_driver_sql(_SET_CONTEXT, (token,))
            return conn.exec_driver_sql(CALL, args or (c.tenant_id, c.agent_id, c.instructions, c.tier, c.limit_mode, c.token_limit)).scalar_one()  # fmt: skip
    except DBAPIError as error:
        return str(getattr(error.orig, "sqlstate", None))
    finally:
        engine.dispose()


def setup(cluster: Cluster) -> tuple[Creator, UUID, UUID]:
    staff, tenant, _ = world(cluster)
    add = make(tenant)
    assert add_specialist(cluster, staff.user, add) == "ok"
    return staff, tenant, add.agent_id


def published(cluster: Cluster, agent: UUID) -> tuple[int, str, str]:
    with cluster.admin() as conn:
        return tuple(conn.execute("SELECT v.version, v.tier, v.instructions FROM nexoro.agent_publications AS p JOIN nexoro.agent_versions AS v ON v.agent_id = p.agent_id AND v.version = p.version WHERE p.agent_id = %s ORDER BY p.version DESC LIMIT 1", [agent]).fetchone())  # type: ignore[return-value]  # fmt: skip


def limits(cluster: Cluster, agent: UUID) -> list[int]:
    with cluster.admin() as conn:
        return [r[0] for r in conn.execute("SELECT token_limit FROM nexoro.token_budgets WHERE agent_id = %s AND scope = 'agent'", [agent]).fetchall()]  # fmt: skip


def versions(cluster: Cluster, agent: UUID) -> int:
    return count(cluster, "SELECT count(*) FROM nexoro.agent_versions WHERE agent_id = %s", agent)


def test_a_new_version_is_published_with_one_audit_row_and_the_old_one_is_kept(
    pg_cluster: Cluster,
) -> None:
    staff, tenant, agent = setup(pg_cluster)
    assert run(pg_cluster, staff.user, conf(tenant, agent)) == 2
    assert published(pg_cluster, agent) == (2, "boss", "Be precise.")
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.agent_versions WHERE agent_id = %s AND version = 1 AND instructions = 'Look things up.' AND tier = 'worker'", agent) == 1  # fmt: skip
    assert run(pg_cluster, staff.user, conf(tenant, agent, instructions="Again.", tier="nano")) == 3
    assert published(pg_cluster, agent) == (3, "nano", "Again.")
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.audit_logs WHERE function = 'configure_agent' AND admin_user_id = %s AND detail->>'agent_id' = %s::text", staff.user, agent) == 2  # fmt: skip
    assert count(pg_cluster, "SELECT count(*) FROM nexoro.agent_versions WHERE agent_id = %s AND created_by = %s AND version > 1", agent, staff.user) == 2  # fmt: skip


def test_the_token_limit_can_be_set_changed_kept_and_cleared(pg_cluster: Cluster) -> None:
    staff, tenant, agent = setup(pg_cluster)
    assert limits(pg_cluster, agent) == []
    run(pg_cluster, staff.user, conf(tenant, agent, limit_mode="set", token_limit=500))
    assert limits(pg_cluster, agent) == [500]
    run(pg_cluster, staff.user, conf(tenant, agent, limit_mode="set", token_limit=900))
    assert limits(pg_cluster, agent) == [900]  # one row, updated
    run(pg_cluster, staff.user, conf(tenant, agent))
    assert limits(pg_cluster, agent) == [900]  # keep
    run(pg_cluster, staff.user, conf(tenant, agent, limit_mode="clear"))
    assert limits(pg_cluster, agent) == []


@pytest.mark.parametrize("changes", [{"tier": "nano"}, {"limit_mode": "clear"}, {"token_limit": "5"}, {"agent": str(uuid4())}, {"tenant": str(uuid4())}, {"instructions_sha256": "0" * 64}, {"purpose": "platform_add_specialist"}])  # fmt: skip
def test_a_claim_that_differs_from_the_arguments_is_refused(
    pg_cluster: Cluster, changes: dict[str, Any]
) -> None:
    staff, tenant, agent = setup(pg_cluster)
    c = conf(tenant, agent)
    forged = Change(**{**c.__dict__, "changes": changes})
    assert run(pg_cluster, staff.user, c, claim=forged) == DENIED
    assert versions(pg_cluster, agent) == 1


def test_non_staff_inactive_staff_and_another_workspaces_context_are_refused(
    pg_cluster: Cluster,
) -> None:
    staff, tenant, agent = setup(pg_cluster)
    for who in (Creator(pg_cluster, admin=False), Creator(pg_cluster, active=False)):
        assert run(pg_cluster, who.user, conf(tenant, agent)) == DENIED
    _, other, _ = world(pg_cluster)
    c = conf(other, agent)
    assert run(pg_cluster, staff.user, c, args=(tenant, agent, c.instructions, c.tier, c.limit_mode, None)) == DENIED  # fmt: skip
    assert versions(pg_cluster, agent) == 1


def test_the_same_claim_cannot_be_used_twice(pg_cluster: Cluster) -> None:
    staff, tenant, agent = setup(pg_cluster)
    c = conf(tenant, agent)
    assert run(pg_cluster, staff.user, c) == 2
    assert run(pg_cluster, staff.user, c) != 3 and versions(pg_cluster, agent) == 2


@pytest.mark.parametrize("changes", [{"instructions": ""}, {"instructions": "x" * 8001}, {"tier": "huge"}, {"limit_mode": "set"}, {"limit_mode": "set", "token_limit": 0}, {"limit_mode": "set", "token_limit": 10**12 + 1}, {"limit_mode": "keep", "token_limit": 5}, {"limit_mode": "bogus"}])  # fmt: skip
def test_invalid_details_are_refused_and_leave_nothing(
    pg_cluster: Cluster, changes: dict[str, Any]
) -> None:
    staff, tenant, agent = setup(pg_cluster)
    assert run(pg_cluster, staff.user, conf(tenant, agent, **changes)) == INVALID
    assert versions(pg_cluster, agent) == 1 and limits(pg_cluster, agent) == []


def test_an_unknown_other_workspace_or_retired_agent_is_refused(pg_cluster: Cluster) -> None:
    staff, tenant, agent = setup(pg_cluster)
    assert run(pg_cluster, staff.user, conf(tenant, uuid4())) == INVALID
    _, other, other_agent = setup(pg_cluster)
    assert run(pg_cluster, staff.user, conf(tenant, other_agent)) == INVALID
    with pg_cluster.admin() as conn:
        conn.execute("UPDATE nexoro.agents SET lifecycle = 'retired' WHERE id = %s", [agent])
    assert run(pg_cluster, staff.user, conf(tenant, agent)) == INVALID
    assert versions(pg_cluster, agent) == 1 and versions(pg_cluster, other_agent) == 1


def test_the_application_role_cannot_write_versions_or_limits_on_its_own(
    pg_cluster: Cluster,
) -> None:
    _, tenant, agent = setup(pg_cluster)
    engine = pg_cluster.app_engine(pool_size=1)
    try:
        for sql, params in (
            ("INSERT INTO nexoro.agent_versions (agent_id, tenant_id, version, instructions, created_by, tier) VALUES (%s, %s, 2, 'x', gen_random_uuid(), 'worker')", (agent, tenant)),
            ("INSERT INTO nexoro.token_budgets (tenant_id, scope, agent_id, token_limit, created_by) VALUES (%s, 'agent', %s, 5, gen_random_uuid())", (tenant, agent)),
        ):  # fmt: skip
            with pytest.raises(Exception), engine.begin() as c:  # noqa: B017, PT011 - no signed context: refused
                c.exec_driver_sql(sql, params)
    finally:
        engine.dispose()
    assert versions(pg_cluster, agent) == 1 and limits(pg_cluster, agent) == []
