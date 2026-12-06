# ruff: noqa: E501, F811, S608
"""S1-T15 (``rw1_0001``) on a REAL PostgreSQL 17 (disposable local cluster; skipped unless NEXORO_IT_PG_BIN is set): the
database itself tells owners and members from viewers on WRITES. Every statement runs as the application role under a
signed tenant context for a REAL membership row; the role is read from the membership table, never from the token."""

from uuid import uuid4

import pytest

from tests.test_pg_integration import DbError, Stack, fresh_cluster, pg_cluster, stack  # noqa: F401
from tests.test_pg_service_paths import AID, DRAFT, Tenant, messages, refused

pytestmark = pytest.mark.pgreal

TASK_INSERT = (
    "INSERT INTO nexoro.tasks (id, tenant_id, title, description, status, origin, tool_scope, idempotency_key, created_by) "
    "VALUES (%s, %s, 'x', 'x', %s, %s, %s::text[], %s, %s)"
)


def world(stack: Stack) -> Tenant:
    a = AID()
    messages(a)
    return Tenant(stack, a)


def counts(stack: Stack, t: Tenant) -> dict[str, int]:
    tables = (
        "connections",
        "connection_credentials",
        "channels",
        "channel_agents",
        "agents",
        "tasks",
    )
    return {n: stack.read(t.owner, f"SELECT count(*) FROM nexoro.{n}", ())[0][0] for n in tables}


def test_a_viewer_cannot_change_or_remove_any_managed_row_and_an_owner_can(stack: Stack) -> None:
    t = world(stack)
    agent = stack.agent(t.owner)
    t.repo.assign(t.po, t.channel.id, agent, can_send=False)
    stack.task(t.owner, agent)
    before = counts(stack, t)
    v = t.viewer
    updates = {
        "connections": "UPDATE nexoro.connections SET label = 'viewer'",
        "channels": "UPDATE nexoro.channels SET status = status",
        "channel_agents": "UPDATE nexoro.channel_agents SET can_send = true",
        "agents": "UPDATE nexoro.agents SET role = role",
        "tasks": "UPDATE nexoro.tasks SET status = status",
    }
    deletes = (
        "connections",
        "connection_credentials",
        "channels",
        "channel_agents",
        "agents",
        "tasks",
    )
    for table, statement in updates.items():
        assert refused(stack, v, statement) in ("none", "policy"), table  # it touches no row
        assert stack.sql(t.owner, statement.replace("'viewer'", "'owner'"), ()) >= 1, (
            table
        )  # the owner can
    for table in deletes:
        assert refused(stack, v, f"DELETE FROM nexoro.{table}") in ("none", "policy"), table
    assert stack.sql(t.owner, "UPDATE nexoro.connection_credentials SET key_id = key_id", ()) >= 1
    assert refused(stack, v, "UPDATE nexoro.connection_credentials SET key_id = 'x'") in (
        "none",
        "policy",
    )
    assert counts(stack, t) == before  # nothing the viewer tried removed or added anything


def test_a_viewer_cannot_insert_managed_rows_and_the_connector_task_shape_is_the_only_exception(
    stack: Stack,
) -> None:
    t = world(stack)
    v = t.viewer

    def task(status: str, origin: str, scope: str) -> tuple[object, ...]:
        return (uuid4(), v.tenant, status, origin, scope, f"k-{uuid4()}", v.user)

    for label, params in {
        "an api task": task("pending", "api", f"{{{DRAFT}}}"),
        "a connector task with a tool outside the service rule": task(
            "pending", "connector", "{sandbox.run}"
        ),
    }.items():
        assert refused(stack, v, TASK_INSERT, params) in ("policy", "23514"), label
    assert (
        refused(stack, v, TASK_INSERT, task("pending", "connector", f"{{{DRAFT}}}")) == "ok"
    )  # a connector task inside the service rule is allowed


def test_a_member_and_an_owner_keep_their_rights_and_a_viewer_keeps_only_reads(
    stack: Stack,
) -> None:
    t = world(stack)
    member = stack.member(t.owner.tenant, role="member")
    assert stack.sql(member, "UPDATE nexoro.connections SET label = 'by member'", ()) >= 1
    assert stack.read(t.viewer, "SELECT label FROM nexoro.connections", ()) == [
        ("by member",)
    ]  # reads still work
    assert stack.read(member, "SELECT count(*) FROM nexoro.channels", ()) == [(1,)]


def test_a_removed_or_deactivated_membership_cannot_write_at_all(stack: Stack) -> None:
    t = world(stack)
    member = stack.member(t.owner.tenant, role="member")
    with stack.cluster.admin() as c:
        c.execute(
            "UPDATE nexoro.memberships SET status = 'suspended' WHERE user_id = %s", [member.user]
        )
    with pytest.raises(DbError):
        stack.sql(member, "UPDATE nexoro.connections SET label = 'x'", ())


def test_the_application_role_cannot_call_the_role_lookup_directly_or_forge_a_role(
    stack: Stack,
) -> None:
    t = world(stack)
    with pytest.raises(DbError):
        stack.sql(
            t.owner,
            "SELECT nexoro_auth.confirm_tenant_role(%s, %s)",
            (t.owner.user, t.owner.tenant),
        )
    assert stack.read(t.owner, "SELECT nexoro_sec.current_tenant_role()", ()) == [("owner",)]
    assert stack.read(t.viewer, "SELECT nexoro_sec.current_tenant_role()", ()) == [("viewer",)]
    # a context for another workspace's member never makes this workspace's rows writable
    other = stack.member()
    assert refused(
        stack,
        other,
        "UPDATE nexoro.connections SET label = 'x' WHERE tenant_id = %s",
        (t.owner.tenant,),
    ) in ("none", "policy")


def test_every_tool_the_code_lets_a_service_scope_fits_the_migrations_rule() -> None:
    import re

    from app.db.role_write_sql import DRAFT_TOOL, SEND_TOOL_PATTERN
    from app.tasks.service import PENDING_CONNECTOR_TOOLS, SERVICE_TASK_TOOLS

    for tool in (*SERVICE_TASK_TOOLS, *PENDING_CONNECTOR_TOOLS):
        assert tool == DRAFT_TOOL or re.fullmatch(SEND_TOOL_PATTERN, tool), tool
    assert not re.fullmatch(SEND_TOOL_PATTERN, "sandbox.run")
