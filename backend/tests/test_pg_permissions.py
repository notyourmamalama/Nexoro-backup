# ruff: noqa: E501, F401, F811, SLF001, S608
"""``ad10_0001`` on a real PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): staff set which agents use a client's
mailbox and connection. Claims, staff checks and workspace boundaries are enforced by the database."""

from uuid import uuid4

import pytest

from app.db.tenant_context import PermissionChange
from app.skills.errors import ConflictError, InvalidReferenceError
from tests.pg_support import Cluster
from tests.test_pg_admin_tenant import Staff as Creator
from tests.test_pg_admin_tenant import count
from tests.test_pg_integration import pg_cluster
from tests.test_pg_staff_integrations import (
    DENIED,
    INBOX,
    INVALID,
    Forged,
    Rig,
    raw,
)

pytestmark = pytest.mark.pgreal

SET = "SELECT nexoro_admin.set_channel_access(%s, %s, %s, %s)"
GRANT = "SELECT nexoro_admin.grant_connection(%s, %s, %s)"


@pytest.fixture
def rig(pg_cluster: Cluster) -> Rig:
    return Rig(pg_cluster)


def change(rig: Rig, action: str, target, agent, can_send=None) -> None:  # type: ignore[no-untyped-def]
    rig.repo.change_permission(rig.staff.user, PermissionChange(rig.tenant, action, target, agent, can_send))  # fmt: skip


def shared_channel(rig: Rig):  # type: ignore[no-untyped-def]
    connection = rig.connect()
    channel, _ = rig.service.provision_channel(rig.staff.user, rig.tenant, connection, "desk", "Desk", None, False)  # fmt: skip
    return connection, channel


def test_staff_give_change_and_remove_an_agents_use_of_a_shared_mailbox(rig: Rig) -> None:
    _, channel = shared_channel(rig)
    agent, c = rig.agent(), rig.cluster
    change(rig, "set_channel_access", channel, agent, False)
    q = "SELECT count(*) FROM nexoro.channel_agents WHERE channel_id = %s AND agent_id = %s AND can_send = %s AND granted_by = %s"
    assert count(c, q, channel, agent, False, rig.staff.user) == 1
    change(rig, "set_channel_access", channel, agent, True)
    assert (
        count(c, q, channel, agent, True, rig.staff.user) == 1
    )  # changed in place, not duplicated
    assert count(c, "SELECT count(*) FROM nexoro.audit_logs WHERE function = 'set_channel_access' AND admin_user_id = %s AND detail->>'agent_id' = %s::text", rig.staff.user, agent) == 2  # fmt: skip
    change(rig, "remove_channel_access", channel, agent)
    assert (
        count(c, "SELECT count(*) FROM nexoro.channel_agents WHERE channel_id = %s", channel) == 0
    )
    with pytest.raises(InvalidReferenceError):
        change(rig, "remove_channel_access", channel, agent)
    assert count(c, "SELECT count(*) FROM nexoro.audit_logs WHERE function = 'remove_channel_access'") == 1  # fmt: skip


def test_a_dedicated_mailbox_keeps_its_one_agent_but_its_send_flag_can_change(rig: Rig) -> None:
    connection, agent = rig.connect(), rig.agent()
    channel, _ = rig.service.provision_channel(rig.staff.user, rig.tenant, connection, "desk", "Desk", agent, False)  # fmt: skip
    with pytest.raises(InvalidReferenceError):
        change(rig, "set_channel_access", channel, rig.agent(), False)  # a second agent
    change(rig, "set_channel_access", channel, agent, True)
    assert count(rig.cluster, "SELECT count(*) FROM nexoro.channel_agents WHERE channel_id = %s AND can_send", channel) == 1  # fmt: skip


def test_unusable_channels_agents_and_other_workspaces_are_refused(rig: Rig) -> None:
    _, channel = shared_channel(rig)
    agent, c = rig.agent(), rig.cluster
    with pytest.raises(InvalidReferenceError):
        change(rig, "set_channel_access", uuid4(), agent, False)
    other = Rig(c)
    with pytest.raises(InvalidReferenceError):
        change(rig, "set_channel_access", channel, other.agent(), False)  # another client's agent
    with c.admin() as conn:
        conn.execute("UPDATE nexoro.agents SET lifecycle = 'retired' WHERE id = %s", [agent])
    with pytest.raises(InvalidReferenceError):
        change(rig, "set_channel_access", channel, agent, False)
    with c.admin() as conn:
        conn.execute("UPDATE nexoro.agents SET lifecycle = 'active' WHERE id = %s", [agent])
        conn.execute("UPDATE nexoro.channels SET status = 'deactivated' WHERE id = %s", [channel])
    with pytest.raises(InvalidReferenceError):
        change(rig, "set_channel_access", channel, agent, False)
    assert count(c, "SELECT count(*) FROM nexoro.channel_agents WHERE tenant_id = %s", rig.tenant) == 0  # fmt: skip


def test_a_grant_is_made_with_its_event_and_audit_and_removed_again(rig: Rig) -> None:
    connection, agent, c = rig.connect(), rig.agent(), rig.cluster
    change(rig, "grant_connection", connection, agent)
    assert count(c, "SELECT count(*) FROM nexoro.connection_agent_grants WHERE connection_id = %s AND agent_id = %s AND granted_by = %s", connection, agent, rig.staff.user) == 1  # fmt: skip
    assert count(c, "SELECT count(*) FROM nexoro.connection_events WHERE connection_id = %s AND event_type = 'granted' AND actor_id = %s AND agent_id = %s", connection, rig.staff.user, agent) == 1  # fmt: skip
    with pytest.raises(ConflictError):
        change(rig, "grant_connection", connection, agent)
    change(rig, "ungrant_connection", connection, agent)
    assert count(c, "SELECT count(*) FROM nexoro.connection_agent_grants WHERE connection_id = %s", connection) == 0  # fmt: skip
    assert count(c, "SELECT count(*) FROM nexoro.connection_events WHERE connection_id = %s AND event_type = 'ungranted' AND actor_id = %s", connection, rig.staff.user) == 1  # fmt: skip
    with pytest.raises(InvalidReferenceError):
        change(rig, "ungrant_connection", connection, agent)
    for fn in ("grant_connection", "ungrant_connection"):
        assert count(c, "SELECT count(*) FROM nexoro.audit_logs WHERE function = %s AND admin_user_id = %s", fn, rig.staff.user) >= 1  # fmt: skip


def test_nothing_new_is_granted_on_a_revoked_connection_or_to_a_retired_agent(rig: Rig) -> None:
    connection, agent, c = rig.connect(), rig.agent(), rig.cluster
    change(rig, "grant_connection", connection, agent)
    with c.admin() as conn:
        conn.execute("UPDATE nexoro.connections SET status = 'revoked', revoked_at = now() WHERE id = %s", [connection])  # fmt: skip
    change(rig, "ungrant_connection", connection, agent)  # tidying up stays possible
    with pytest.raises(InvalidReferenceError):
        change(rig, "grant_connection", connection, agent)
    with pytest.raises(InvalidReferenceError):
        change(rig, "grant_connection", Rig(c).connect(), agent)  # another client's connection


def test_the_database_refuses_forged_wrong_staff_and_reused_claims(rig: Rig) -> None:
    c, tenant, staff = rig.cluster, rig.tenant, rig.staff.user
    connection, channel = shared_channel(rig)
    agent = rig.agent()
    grant = PermissionChange(tenant, "grant_connection", connection, agent)
    args = (tenant, connection, agent)
    for changes in ({"agent": str(uuid4())}, {"target": str(uuid4())}, {"purpose": "platform_ungrant_connection"}, {"tenant": str(uuid4())}, {"v": 2}):  # fmt: skip
        assert raw(c, staff, tenant, Forged(grant, changes), GRANT, args) == DENIED, changes
    for who in (Creator(c, admin=False), Creator(c, active=False)):
        assert raw(c, who.user, tenant, grant, GRANT, args) == DENIED
    other = Rig(c)
    assert raw(c, staff, other.tenant, PermissionChange(other.tenant, "grant_connection", connection, agent), GRANT, (other.tenant, connection, agent)) == INVALID  # fmt: skip
    assert raw(c, staff, tenant, grant, GRANT, args) == "ok"
    assert raw(c, staff, tenant, grant, GRANT, args) != "ok"  # a used claim
    access = PermissionChange(tenant, "set_channel_access", channel, agent, False)
    sargs = (tenant, channel, agent, False)
    for changes in ({"can_send": True}, {"purpose": "platform_remove_channel_access"}, {"target": str(uuid4())}):  # fmt: skip
        assert raw(c, staff, tenant, Forged(access, changes), SET, sargs) == DENIED, changes
    assert raw(c, staff, tenant, PermissionChange(tenant, "set_channel_access", channel, agent), SET, sargs) == DENIED  # a claim without the send flag  # fmt: skip
    assert raw(c, staff, tenant, access, SET, sargs) == "ok"


from app.admin.postgres import PostgresAdminTenantRepository  # noqa: E402
from app.connectors.models import ExecutionStatus  # noqa: E402
from tests.test_pg_connection_permissions import Perm  # noqa: E402
from tests.test_pg_integration import Stack, stack  # noqa: E402


def test_a_staff_grant_lets_the_real_executor_call_and_a_staff_ungrant_refuses_the_next_call(
    stack: Stack,
) -> None:
    perm = Perm(
        stack
    )  # tenant A with a connected mailbox and an agent that holds the skill; no grant
    conn, tenant, agent = perm.connection.id, perm.a.po.tenant.tenant_id, perm.a.agent
    staff = Creator(stack.cluster)
    repo = PostgresAdminTenantRepository(stack.engine, stack.signer)
    refused = perm.a.invoke(conn)
    assert (refused.execution.status, refused.execution.error_code) == (ExecutionStatus.DENIED, "connection_not_granted")  # fmt: skip
    repo.change_permission(staff.user, PermissionChange(tenant, "grant_connection", conn, agent))
    allowed = perm.a.invoke(conn)
    assert (allowed.execution.status, allowed.execution.error_code) == (ExecutionStatus.SUCCEEDED, None)  # fmt: skip
    assert perm.api_calls() == 1
    repo.change_permission(staff.user, PermissionChange(tenant, "ungrant_connection", conn, agent))
    after = perm.a.invoke(conn)
    assert (after.execution.status, after.execution.error_code) == (ExecutionStatus.DENIED, "connection_not_granted")  # fmt: skip
    assert perm.api_calls() == 1  # the refused call never reached the provider
    assert perm.events(conn)[-2:] == ["granted", "ungranted"]
