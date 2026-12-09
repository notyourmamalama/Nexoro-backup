# ruff: noqa: E501, S608, F811
"""``dk1_0001`` on a real PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): the database itself
keeps one live desktop per agent, refuses another agent's task, isolates tenants and freezes closed rows."""

from uuid import uuid4

import pytest

from tests.test_pg_integration import DbError, Stack, pg_cluster, stack  # noqa: F401

pytestmark = pytest.mark.pgreal

INSERT = "INSERT INTO nexoro.agent_desktops (id, tenant_id, agent_id, backend, created_by) VALUES (%s, %s, %s, 'in_process', %s)"


def make(stack: Stack, who, agent, state: str | None = None):  # type: ignore[no-untyped-def]
    desktop = uuid4()
    stack.sql(who, INSERT, (desktop, who.tenant, agent, who.user))
    if state:
        stack.sql(
            who, "UPDATE nexoro.agent_desktops SET state = %s WHERE id = %s", (state, desktop)
        )
    return desktop


def code(stack: Stack, who, statement: str, params: tuple = ()) -> str:  # type: ignore[no-untyped-def]
    with pytest.raises(DbError) as raised:
        stack.sql(who, statement, params)
    return raised.value.code


def test_one_live_desktop_per_agent_and_a_new_one_after_it_closes(stack: Stack) -> None:
    who = stack.member()
    one, other = stack.agent(who), stack.agent(who)
    first = make(stack, who, one)
    assert code(stack, who, INSERT, (uuid4(), who.tenant, one, who.user)) == "23505"
    make(stack, who, other)  # a different agent has its own
    stack.sql(
        who,
        "UPDATE nexoro.agent_desktops SET state = 'closed', closed_at = now(), close_reason = 'done' WHERE id = %s",
        (first,),
    )
    make(stack, who, one)  # closing frees the agent for a replacement


def test_only_the_agents_own_task_can_attach(stack: Stack) -> None:
    who = stack.member()
    mine, theirs = stack.agent(who), stack.agent(who)
    own_task, foreign_task = stack.task(who, mine), stack.task(who, theirs)
    desktop = make(stack, who, mine, "ready")
    attach = "UPDATE nexoro.agent_desktops SET state = 'busy', attached_task_id = %s WHERE id = %s"
    assert code(stack, who, attach, (foreign_task.id, desktop)) == "23503"
    assert stack.sql(who, attach, (own_task.id, desktop)) == 1
    # busy needs a task, and a task needs busy
    assert (
        code(
            stack,
            who,
            "UPDATE nexoro.agent_desktops SET attached_task_id = NULL WHERE id = %s",
            (desktop,),
        )
        == "23514"
    )


def test_tenants_are_isolated_and_agents_cannot_be_borrowed(stack: Stack) -> None:
    a, b = stack.member(), stack.member()
    agent_a = stack.agent(a)
    desktop = make(stack, a, agent_a)
    assert stack.read(b, "SELECT id FROM nexoro.agent_desktops WHERE id = %s", (desktop,)) == []
    assert (
        stack.sql(b, "UPDATE nexoro.agent_desktops SET state = 'ready' WHERE id = %s", (desktop,))
        == 0
    )
    assert code(stack, b, INSERT, (uuid4(), b.tenant, agent_a, b.user)) in {
        "23503",
        "42501",
    }  # not B's agent


def test_closed_rows_are_frozen_identity_is_immutable_and_nothing_is_deleted(stack: Stack) -> None:
    who = stack.member()
    agent = stack.agent(who)
    desktop = make(stack, who, agent)
    stack.sql(
        who,
        "UPDATE nexoro.agent_desktops SET state = 'failed', closed_at = now(), close_reason = 'health' WHERE id = %s",
        (desktop,),
    )
    assert (
        stack.sql(
            who,
            "UPDATE nexoro.agent_desktops SET state = 'ready', closed_at = NULL WHERE id = %s",
            (desktop,),
        )
        == 0
    )
    assert (
        code(
            stack,
            who,
            "UPDATE nexoro.agent_desktops SET agent_id = %s WHERE id = %s",
            (uuid4(), desktop),
        )
        == "42501"
    )
    assert (
        code(stack, who, "DELETE FROM nexoro.agent_desktops WHERE id = %s", (desktop,)) == "42501"
    )


def test_the_manager_runs_the_whole_lifecycle_on_real_postgres(stack: Stack) -> None:
    from app.sandbox.desktop import DesktopManager, DesktopState, FakeDesktopBackend
    from app.sandbox.desktop_postgres import PostgresDesktopRepository
    from app.skills.errors import ConflictError
    from tests.test_pg_integration import principal_of

    who = stack.member()
    p = principal_of(who)
    backend = FakeDesktopBackend()
    manager = DesktopManager(PostgresDesktopRepository(stack.engine, stack.signer), backend)
    mine, theirs = stack.agent(who), stack.agent(who)
    desktop, other = manager.ensure(p, mine), manager.ensure(p, theirs)
    assert desktop.id != other.id and manager.ensure(p, mine).id == desktop.id
    foreign = stack.task(who, theirs)
    with pytest.raises(ConflictError):  # the database refuses another agent's task
        manager.attach(p, desktop, foreign.id)
    busy = manager.attach(p, desktop, stack.task(who, mine).id)
    assert busy is not None and busy.state is DesktopState.BUSY
    assert manager.attach(p, desktop, stack.task(who, mine).id) is None  # queued
    ready = manager.release(p, busy)
    assert ready is not None and ready.state is DesktopState.READY
    backend.unhealthy.add(next(h for h, (_, a) in backend.live.items() if a == mine))
    assert manager.check(p, ready) is not None and manager.check(p, ready) is None  # two misses
    assert manager.shutdown_tenant(p, "tenant_suspended") == 1 and backend.live == {}
    states = stack.read(
        who, "SELECT state, close_reason FROM nexoro.agent_desktops ORDER BY created_at"
    )
    assert sorted(states) == [("closed", "tenant_suspended"), ("failed", "health_failed")]


def test_the_manager_reads_the_plan_limit_from_the_entitlements_on_real_postgres(
    stack: Stack,
) -> None:
    from app.admin.postgres import PostgresAdminTenantRepository
    from app.db.tenant_context import PlanDefinition, SubscriptionChange
    from app.sandbox.desktop import DesktopError, DesktopManager, FakeDesktopBackend
    from app.sandbox.desktop_postgres import PostgresDesktopRepository
    from tests.test_pg_admin_tenant import Staff
    from tests.test_pg_integration import principal_of

    who = stack.member()
    p, staff = principal_of(who), Staff(stack.cluster)
    repo = PostgresDesktopRepository(stack.engine, stack.signer)
    assert repo.max_desktops(p) is None  # no entitlements row: no plan limit
    admin = PostgresAdminTenantRepository(stack.engine, stack.signer)
    admin.set_plan(staff.user, PlanDefinition("one-desk", "One", True, None, 1, None, True))
    admin.set_subscription(staff.user, SubscriptionChange(who.tenant, "one-desk", "active"))
    assert repo.max_desktops(p) == 1
    manager = DesktopManager(repo, FakeDesktopBackend())
    manager.ensure(p, stack.agent(who))
    with pytest.raises(DesktopError):
        manager.ensure(p, stack.agent(who))
