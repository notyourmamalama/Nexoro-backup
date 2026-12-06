# ruff: noqa: E501, F401, F811, SLF001, S608
"""``ad11_0001`` and the enforcement in ``app.entitlements`` on a real PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is
set): staff set a client's features and limits; the client's own API (real services over the database) is refused past
them; nothing else is affected."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from httpx import Response

from app.admin.postgres import PostgresAdminTenantRepository
from app.agents.models import AgentCreate
from app.comms.service import ChannelService
from app.db.tenant_context import EntitlementChange
from app.entitlements import AGENT_LIMIT, MAILBOXES_OFF, EntitlementError
from app.skills.errors import InvalidReferenceError
from tests.pg_support import Cluster, principal_of
from tests.test_agentmail import API
from tests.test_pg_admin_tenant import Staff as Creator
from tests.test_pg_admin_tenant import count
from tests.test_pg_agentmail import Tenant
from tests.test_pg_integration import Stack, fresh_cluster, pg_cluster, stack  # noqa: F401
from tests.test_pg_staff_integrations import DENIED, Forged, raw

pytestmark = pytest.mark.pgreal

SQL = "SELECT nexoro_admin.set_entitlements(%s, %s, %s)"


class Plan:
    def __init__(self, stack: Stack) -> None:
        self.stack = stack
        self.t = Tenant(stack)
        self.tenant = self.t.owner.tenant
        self.staff = Creator(stack.cluster)
        self.repo = PostgresAdminTenantRepository(stack.engine, stack.signer)
        self.t.api.responses[f"{API}/inboxes"] = Response(
            200, json={"inbox_id": "new@agentmail.to", "email": "new@agentmail.to"}
        )
        self.channels = ChannelService(self.t.channels, self.t.svc, self.t.registry, stack.agents)

    def set(self, mailboxes: bool = True, max_agents: int | None = None) -> None:
        self.repo.set_entitlements(self.staff.user, EntitlementChange(self.tenant, mailboxes, max_agents))  # fmt: skip

    def agent(self) -> object:
        return self.stack.agents.create(self.t.po, AgentCreate(name="a", instructions="work"))

    def mailbox(self, name: str = "new") -> object:
        return self.channels.provision(self.t.po, self.t.connection.id, name, "New")

    def inbox_posts(self) -> int:
        return len([r for r in self.t.api.requests if r.method == "POST" and str(r.url).endswith("/inboxes")])  # fmt: skip


@pytest.fixture
def plan(stack: Stack) -> Plan:
    return Plan(stack)


def test_without_a_row_everything_is_allowed(plan: Plan) -> None:
    for _ in range(3):
        plan.agent()
    plan.mailbox()


def test_a_disabled_mailbox_feature_refuses_before_the_provider_is_asked_and_can_be_turned_on_again(plan: Plan) -> None:  # fmt: skip
    plan.set(mailboxes=False)
    with pytest.raises(EntitlementError) as refused:
        plan.mailbox()
    assert refused.value.code == MAILBOXES_OFF
    assert plan.inbox_posts() == 0  # no inbox was created (and paid for) at the provider
    assert count(plan.stack.cluster, "SELECT count(*) FROM nexoro.channels WHERE tenant_id = %s AND id <> %s", plan.tenant, plan.t.channel.id) == 0  # fmt: skip
    plan.agent()  # other features are unaffected
    plan.set(mailboxes=True)
    plan.mailbox()
    assert plan.inbox_posts() == 1


def test_the_agent_limit_refuses_the_next_agent_counts_only_active_ones_and_follows_changes(plan: Plan) -> None:  # fmt: skip
    plan.set(max_agents=2)
    first, _ = plan.agent(), plan.agent()
    with pytest.raises(EntitlementError) as refused:
        plan.agent()
    assert refused.value.code == AGENT_LIMIT
    with plan.stack.cluster.admin() as conn:
        conn.execute("UPDATE nexoro.agents SET lifecycle = 'retired' WHERE id = %s", [first.id])  # type: ignore[attr-defined]
    plan.agent()  # a retired agent makes room
    with pytest.raises(EntitlementError):
        plan.agent()
    plan.set(max_agents=3)
    plan.agent()
    plan.set(max_agents=None)
    plan.agent()
    assert count(plan.stack.cluster, "SELECT count(*) FROM nexoro.agents WHERE tenant_id = %s AND lifecycle = 'active'", plan.tenant) == 4  # fmt: skip


def test_a_limit_below_the_current_count_stops_new_agents_but_removes_none(plan: Plan) -> None:
    for _ in range(3):
        plan.agent()
    plan.set(max_agents=1)
    with pytest.raises(EntitlementError):
        plan.agent()
    assert count(plan.stack.cluster, "SELECT count(*) FROM nexoro.agents WHERE tenant_id = %s", plan.tenant) == 3  # fmt: skip


def test_two_creations_at_once_cannot_both_take_the_last_place(plan: Plan) -> None:
    plan.set(max_agents=1)

    def attempt(_: int) -> str:
        try:
            plan.agent()
            return "made"
        except EntitlementError:
            return "refused"

    with ThreadPoolExecutor(2) as pool:
        results = sorted(pool.map(attempt, range(2)))
    assert results == ["made", "refused"]


def test_one_clients_plan_does_not_touch_another(plan: Plan) -> None:
    other = Plan(plan.stack)
    plan.set(mailboxes=False, max_agents=0)
    other.agent()
    other.mailbox()


def test_changes_are_audited_with_old_and_new_values(plan: Plan) -> None:
    plan.set(mailboxes=False, max_agents=5)
    plan.set(mailboxes=True, max_agents=None)
    with plan.stack.cluster.admin() as conn:
        rows = conn.execute("SELECT detail FROM nexoro.audit_logs WHERE function = 'set_entitlements' AND admin_user_id = %s ORDER BY id", [plan.staff.user]).fetchall()  # fmt: skip
    seen = {(d["mailboxes_from"], d["mailboxes_to"], d["max_agents_from"], d["max_agents_to"]) for (d,) in rows}  # fmt: skip
    assert seen == {(True, False, None, 5), (False, True, 5, None)}


def test_the_database_refuses_forged_wrong_staff_and_reused_claims_and_bad_values(plan: Plan) -> None:  # fmt: skip
    c, tenant, staff = plan.stack.cluster, plan.tenant, plan.staff.user
    change = EntitlementChange(tenant, False, 3)
    args = (tenant, False, 3)
    for changes in ({"mailboxes": True}, {"max_agents": 4}, {"purpose": "platform_grant_connection"}, {"tenant": str(uuid4())}):  # fmt: skip
        assert raw(c, staff, tenant, Forged(change, changes), SQL, args) == DENIED, changes
    assert raw(c, staff, tenant, Forged(change, {"max_agents": None}), SQL, args) == DENIED  # a claim without the limit  # fmt: skip
    for who in (Creator(c, admin=False), Creator(c, active=False)):
        assert raw(c, who.user, tenant, change, SQL, args) == DENIED
    assert raw(c, staff, tenant, EntitlementChange(tenant, True, -1), SQL, (tenant, True, -1)) == "22023"  # fmt: skip
    ghost = uuid4()
    assert raw(c, staff, ghost, EntitlementChange(ghost, True, None), SQL, (ghost, True, None)) == "22023"  # fmt: skip
    assert raw(c, staff, tenant, change, SQL, args) == "ok"
    assert raw(c, staff, tenant, change, SQL, args) != "ok"  # a used claim


def test_the_application_role_can_read_but_never_write_entitlements(plan: Plan) -> None:
    plan.set(mailboxes=False)
    engine = plan.stack.cluster.app_engine(pool_size=1)
    try:
        for sql in (
            f"INSERT INTO nexoro.tenant_entitlements (tenant_id, updated_by) VALUES ('{uuid4()}', '{uuid4()}')",
            "UPDATE nexoro.tenant_entitlements SET mailboxes_enabled = true",
            "DELETE FROM nexoro.tenant_entitlements",
        ):
            with pytest.raises(Exception), engine.begin() as conn:  # noqa: B017, PT011 - refused
                conn.exec_driver_sql(sql)
    finally:
        engine.dispose()
    assert count(plan.stack.cluster, "SELECT count(*) FROM nexoro.tenant_entitlements WHERE tenant_id = %s AND NOT mailboxes_enabled", plan.tenant) == 1  # fmt: skip
