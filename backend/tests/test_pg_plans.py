# ruff: noqa: E501, F811
"""``pl1_0001`` on a real PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): plans and subscriptions, the
limits a plan copies into the client's entitlements, and the workspace status the subscription state drives."""

from typing import Any
from uuid import uuid4

import pytest

from app.admin.contract_sql import downgrade_statements, upgrade_statements
from app.admin.postgres import PostgresAdminTenantRepository
from app.agents.models import AgentCreate
from app.core.security.contracts import PermissionDeniedError
from app.db.tenant_context import PlanDefinition, SubscriptionChange
from app.entitlements import AGENT_LIMIT, EntitlementError
from app.skills.errors import InvalidReferenceError
from tests.pg_support import Cluster, principal_of, scalar
from tests.test_pg_admin_tenant import Staff
from tests.test_pg_integration import (  # noqa: F401
    DbError,
    Stack,
    fresh_cluster,
    pg_cluster,
    stack,
)

pytestmark = pytest.mark.pgreal


class Rig:
    def __init__(self, stack: Stack) -> None:
        self.stack = stack
        stack.cluster_scalar = lambda sql, *p: scalar(stack.cluster, sql, list(p))  # type: ignore[attr-defined]
        self.staff = Staff(stack.cluster)
        self.repo = PostgresAdminTenantRepository(stack.engine, stack.signer)
        self.who = stack.member()
        self.tenant = self.who.tenant

    def plan(
        self,
        code: str = "duo",
        agents: int | None = 2,
        desktops: int | None = 1,
        mailboxes: bool = True,
        active: bool = True,
        concurrent: int | None = None,
    ) -> None:
        self.repo.set_plan(
            self.staff.user,
            PlanDefinition(code, code.title(), mailboxes, agents, desktops, concurrent, active),
        )

    def subscribe(self, state: str = "active", plan: str = "duo") -> None:
        self.repo.set_subscription(self.staff.user, SubscriptionChange(self.tenant, plan, state))

    def status(self) -> str:
        return str(
            self.stack.cluster_scalar(
                "SELECT status FROM nexoro.tenants WHERE id = %s", self.tenant
            )
        )

    def new_agent(self) -> object:
        return self.stack.agents.create(
            principal_of(self.who), AgentCreate(name="a", instructions="work")
        )


@pytest.fixture
def rig(stack: Stack) -> Rig:
    return Rig(stack)


def test_a_plan_is_stored_changed_and_audited(rig: Rig) -> None:
    rig.plan("trio", agents=3)
    rig.plan("trio", agents=5, desktops=None)
    row = rig.stack.cluster_scalar("SELECT max_agents FROM nexoro.plans WHERE code = 'trio'")
    assert row == 5
    assert (
        rig.stack.cluster_scalar(
            "SELECT count(*) FROM nexoro.audit_logs WHERE function = 'set_plan' AND admin_user_id = %s",
            rig.staff.user,
        )
        == 2
    )
    with pytest.raises(InvalidReferenceError):
        rig.repo.set_plan(rig.staff.user, PlanDefinition("Bad Code", "x", True, 1, 1, None, True))


def test_a_subscription_copies_the_plan_limits_and_the_api_enforces_them(rig: Rig) -> None:
    rig.plan("duo", agents=2, desktops=1, mailboxes=False)
    rig.subscribe("trialing")
    assert (
        rig.stack.cluster_scalar(
            "SELECT max_agents FROM nexoro.tenant_entitlements WHERE tenant_id = %s", rig.tenant
        )
        == 2
    )
    assert (
        rig.stack.cluster_scalar(
            "SELECT max_desktops FROM nexoro.tenant_entitlements WHERE tenant_id = %s", rig.tenant
        )
        == 1
    )
    rig.new_agent()
    rig.new_agent()
    with pytest.raises(EntitlementError) as refused:
        rig.new_agent()
    assert refused.value.code == AGENT_LIMIT
    # a later change of the plan does NOT change a client already on it ...
    rig.plan("duo", agents=10)
    assert (
        rig.stack.cluster_scalar(
            "SELECT max_agents FROM nexoro.tenant_entitlements WHERE tenant_id = %s", rig.tenant
        )
        == 2
    )
    # ... until staff apply the plan again, and "change a plan" changes what the client may do
    rig.subscribe("active")
    rig.new_agent()
    rig.plan("solo", agents=1)
    rig.subscribe("active", "solo")
    with pytest.raises(EntitlementError):
        rig.new_agent()


def test_canceling_suspends_and_ends_running_tasks_and_reactivating_resumes(rig: Rig) -> None:
    rig.plan()
    rig.subscribe("active")
    agent = rig.new_agent()
    rig.stack.task(rig.who, agent.id)  # type: ignore[attr-defined]
    running = rig.stack.claim(rig.who, "w1")
    assert running is not None and rig.status() == "active"
    rig.subscribe("canceled")
    assert rig.status() == "suspended"
    assert (
        rig.stack.cluster_scalar("SELECT error_code FROM nexoro.tasks WHERE id = %s", running.id)
        == "tenant_suspended"
    )
    rig.subscribe("active")
    assert rig.status() == "active"


def test_only_an_active_platform_admin_may_write_and_a_client_only_reads_its_own_row(
    rig: Rig, stack: Stack
) -> None:
    rig.plan()
    rig.subscribe("active")
    for who in (Staff(stack.cluster, admin=False), Staff(stack.cluster, active=False)):
        with pytest.raises(PermissionDeniedError):
            rig.repo.set_subscription(who.user, SubscriptionChange(rig.tenant, "duo", "canceled"))
        with pytest.raises(PermissionDeniedError):
            rig.repo.set_plan(who.user, PlanDefinition("evil", "x", True, None, None, None, True))
    with pytest.raises(InvalidReferenceError):
        rig.subscribe("active", "no-such-plan")
    with pytest.raises(InvalidReferenceError):
        rig.subscribe("nonsense")
    assert rig.status() == "active"
    assert stack.read(rig.who, "SELECT plan_code, state FROM nexoro.subscriptions") == [
        ("duo", "active")
    ]
    other = stack.member()
    assert stack.read(other, "SELECT 1 FROM nexoro.subscriptions") == []
    for statement in (
        "UPDATE nexoro.subscriptions SET state = 'active'",
        "INSERT INTO nexoro.subscriptions (tenant_id, plan_code, state, changed_by) VALUES (gen_random_uuid(), 'duo', 'active', gen_random_uuid())",
        "DELETE FROM nexoro.subscriptions",
        "SELECT * FROM nexoro.plans",
    ):
        with pytest.raises(DbError) as denied:
            stack.sql(rig.who, statement)
        assert denied.value.code == "42501"


def test_a_concurrency_limit_makes_the_next_task_wait_and_a_plan_change_applies_at_once(
    rig: Rig,
) -> None:
    rig.plan(agents=None, concurrent=1)
    rig.subscribe("active")
    agent = rig.new_agent()
    first, second = rig.stack.task(rig.who, agent.id), rig.stack.task(rig.who, agent.id)  # type: ignore[attr-defined]
    one = rig.stack.claim(rig.who, "w1")
    assert (
        one is not None and rig.stack.claim(rig.who, "w2") is None
    )  # at the limit: it waits, it is not failed
    assert (
        rig.stack.cluster_scalar(
            "SELECT count(*) FROM nexoro.tasks WHERE tenant_id = %s AND status = 'queued'",
            rig.tenant,
        )
        == 1
    )
    other = Rig(rig.stack)  # another client is never delayed by this one's limit
    other.plan("duo")
    other.subscribe("active")
    other_agent = other.new_agent()
    other.stack.task(other.who, other_agent.id)  # type: ignore[attr-defined]
    assert other.stack.claim(other.who, "w3") is not None
    rig.plan(
        agents=None, concurrent=2
    )  # a bigger plan, applied to the client: the very next claim uses it
    rig.subscribe("active")
    assert rig.stack.claim(rig.who, "w2") is not None
    assert {first.id, second.id} == {
        one.id,
        rig.stack.cluster_scalar(
            "SELECT id FROM nexoro.tasks WHERE tenant_id = %s AND id <> %s AND status = 'running'",
            rig.tenant,
            one.id,
        ),
    }


def test_a_downgrade_stops_the_extra_agents_work_but_keeps_the_oldest_agents_running(
    rig: Rig,
) -> None:
    rig.plan("big", agents=None)
    rig.subscribe("active", "big")
    old, middle, newest = rig.new_agent(), rig.new_agent(), rig.new_agent()
    for agent in (newest, middle, old):
        rig.stack.task(rig.who, agent.id)  # type: ignore[attr-defined]
    rig.plan("small", agents=2)
    rig.subscribe("active", "small")
    claimed = [rig.stack.claim(rig.who, f"w{i}") for i in range(3)]
    assert sorted(t.agent_id for t in claimed if t is not None) == sorted([old.id, middle.id])  # type: ignore[attr-defined]
    code = rig.stack.cluster_scalar(
        "SELECT error_code FROM nexoro.tasks WHERE tenant_id = %s AND agent_id = %s",
        rig.tenant,
        newest.id,
    )  # type: ignore[attr-defined]
    assert code == "agent_limit_reached"
    assert (
        rig.stack.cluster_scalar(
            "SELECT count(*) FROM nexoro.task_events WHERE tenant_id = %s AND type = 'task.failed'",
            rig.tenant,
        )
        == 1
    )


def test_a_plan_without_mailboxes_stops_an_existing_mailbox_tool_with_the_fixed_code(
    rig: Rig,
) -> None:
    from app.comms.postgres import PostgresChannelRepository
    from app.connectors.executor import ResourceDenied
    from app.entitlements import MAILBOXES_OFF

    repo = PostgresChannelRepository(rig.stack.engine, rig.stack.signer)
    rig.plan("nomail", mailboxes=False, agents=None)
    rig.subscribe("active", "nomail")
    from app.entitlements import EntitlementError

    with pytest.raises(EntitlementError) as refused:
        repo.require_mailboxes(principal_of(rig.who))
    assert (
        refused.value.code == MAILBOXES_OFF and ResourceDenied(MAILBOXES_OFF).code == MAILBOXES_OFF
    )
    rig.plan("mail", mailboxes=True, agents=None)
    rig.subscribe("active", "mail")
    repo.require_mailboxes(principal_of(rig.who))  # turned back on: allowed again


# ------------------------------------------------------------------ pl2_0001: the grace ends by itself


def _audit(rig: Rig, function: str) -> int:
    return int(
        rig.stack.cluster_scalar(
            "SELECT count(*) FROM nexoro.audit_logs WHERE function = %s AND detail ->> 'tenant_id' = %s",
            function,
            str(rig.tenant),
        )
    )


@pytest.mark.parametrize("closed_first", [False, True])
def test_a_suspension_by_hand_survives_a_change_of_the_contract(
    rig: Rig, closed_first: bool
) -> None:
    rig.plan()
    rig.subscribe()
    if closed_first:
        rig.subscribe("canceled")
        rig.repo.set_status(rig.staff.user, rig.tenant, "active", "a last week to copy files")
        assert rig.status() == "active"
    rig.repo.set_status(rig.staff.user, rig.tenant, "suspended", "misuse")
    rig.subscribe("active")
    assert rig.status() == "suspended"
    rig.subscribe("canceled")
    rig.subscribe("active")
    assert rig.status() == "suspended"


def test_staff_read_the_present_plan_and_the_catalog(rig: Rig) -> None:
    empty = rig.repo.read_subscription(rig.staff.user, rig.tenant)
    assert empty == {"workspace": "active", "subscription": None, "limits": None}
    rig.plan("duo")
    rig.plan("old", active=False)
    rig.subscribe("canceled")
    found = rig.repo.read_subscription(rig.staff.user, rig.tenant)
    assert found["workspace"] == "suspended" and found["limits"]["max_agents"] == 2
    assert found["subscription"] == {
        "plan": "duo",
        "state": "canceled",
        "suspended_workspace": True,
    }
    plans = {p["code"]: p["active"] for p in rig.repo.list_plans(rig.staff.user)}
    assert plans["duo"] is True and plans["old"] is False
    assert _audit(rig, "read_subscription") == 2


def test_only_staff_read_plans(rig: Rig) -> None:
    rig.plan()
    with pytest.raises(PermissionDeniedError):
        rig.repo.read_subscription(rig.who.user, rig.tenant)
    with pytest.raises(PermissionDeniedError):
        rig.repo.list_plans(rig.who.user)
    with pytest.raises(InvalidReferenceError):
        rig.repo.read_subscription(rig.staff.user, uuid4())


def test_the_rollback_refuses_while_the_subscription_keeps_a_client_closed(
    fresh_cluster: Cluster,
) -> None:
    fresh_cluster.migrate()
    fresh_cluster.add_signing_key()

    def run(statements: list[Any]) -> None:
        with fresh_cluster.admin() as conn, conn.transaction():
            for statement in statements:
                conn.execute(statement.sql)

    run(downgrade_statements())
    run(upgrade_statements())
    rig = Rig(Stack(fresh_cluster))
    rig.plan()
    rig.subscribe("canceled")
    with pytest.raises(Exception, match="pl2 rollback refused"):
        run(downgrade_statements())
    rig.subscribe("active")
    run(downgrade_statements())
