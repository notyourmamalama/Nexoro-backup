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


SHOT = ("computer.screenshot",)


def repository(stack: Stack):  # type: ignore[no-untyped-def]
    from app.sandbox.desktop_postgres import PostgresDesktopRepository

    return PostgresDesktopRepository(stack.engine, stack.signer)


def history(stack: Stack, who):  # type: ignore[no-untyped-def]
    return stack.read(
        who, "SELECT state, close_reason FROM nexoro.agent_desktops ORDER BY created_at, closed_at"
    )


def test_the_repository_runs_the_whole_lifecycle(stack: Stack) -> None:
    from app.sandbox.desktop import DesktopError, DesktopState, check
    from app.skills.errors import ConflictError
    from tests.test_pg_integration import principal_of  # type: ignore[attr-defined]

    who = stack.member()
    p, repo = principal_of(who), repository(stack)
    mine, theirs = stack.agent(who), stack.agent(who)
    task, foreign = stack.task(who, mine), stack.task(who, theirs)
    with pytest.raises(ConflictError):  # another agent's task; nothing stays behind
        repo.open(p, mine, foreign.id, "e2b")
    assert repo.list_live(p) == []
    desktop = repo.open(p, mine, task.id, "e2b")
    assert (desktop.state, desktop.attached_task_id) == (DesktopState.BUSY, task.id)
    with pytest.raises(DesktopError, match="desktop_busy"):
        repo.open(p, mine, stack.task(who, mine).id, "e2b")
    assert repo.open(p, theirs, foreign.id, "e2b").id != desktop.id
    assert repo.open(p, mine, task.id, "e2b").id != desktop.id  # the next attempt: a new one
    assert check(repo, p, task.id, True) and check(repo, p, task.id, False)
    assert not check(repo, p, task.id, False)  # the second miss in a row
    assert repo.close(p, foreign.id, "task_ended") and not repo.close(p, foreign.id, "task_ended")
    assert repo.health(p, foreign.id, True) is None and repo.list_live(p) == []
    assert sorted(history(stack, who)) == [
        ("closed", "replaced"), ("closed", "task_ended"), ("failed", "health_failed"),
    ]  # fmt: skip


def test_two_workers_opening_at_once_get_one_desktop(stack: Stack) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from app.sandbox.desktop import DesktopError
    from tests.test_pg_integration import principal_of  # type: ignore[attr-defined]

    who = stack.member()
    p, repo, agent = principal_of(who), repository(stack), stack.agent(who)
    tasks = [stack.task(who, agent).id for _ in range(4)]

    def attempt(task):  # type: ignore[no-untyped-def]
        try:
            return repo.open(p, agent, task, "e2b")
        except DesktopError as refused:
            return refused.code

    with ThreadPoolExecutor(4) as pool:
        got = list(pool.map(attempt, tasks))
    assert got.count("desktop_busy") == 3 and len(repo.list_live(p)) == 1


def test_a_task_that_needs_a_screen_waits_for_its_agents_desktop(stack: Stack) -> None:
    from tests.test_pg_integration import principal_of  # type: ignore[attr-defined]

    who = stack.member()
    p, repo = principal_of(who), repository(stack)
    agent, other = stack.agent(who), stack.agent(who)
    first = stack.task(who, agent, scope=SHOT)
    assert (claimed := stack.claim(who, "w1")) is not None and claimed.id == first.id
    repo.open(p, agent, first.id, "e2b")
    second = stack.task(who, agent, scope=SHOT)
    assert stack.claim(who, "w2") is None  # it stays queued: no attempt is spent
    plain, elsewhere = stack.task(who, agent), stack.task(who, other, scope=SHOT)
    taken = [stack.claim(who, "w2"), stack.claim(who, "w2"), stack.claim(who, "w2")]
    assert [t and t.id for t in taken] == [plain.id, elsewhere.id, None]
    repo.close(p, first.id, "task_ended")
    assert (freed := stack.claim(who, "w2")) is not None and freed.id == second.id
    assert freed.attempts == 1


def test_the_plan_limit_makes_tasks_wait_and_none_fails_them(stack: Stack) -> None:
    from app.admin.postgres import PostgresAdminTenantRepository
    from app.db.tenant_context import PlanDefinition, SubscriptionChange
    from app.sandbox.desktop import DesktopError
    from tests.test_pg_admin_tenant import Staff
    from tests.test_pg_integration import principal_of  # type: ignore[attr-defined]

    who = stack.member()
    p, staff, repo = principal_of(who), Staff(stack.cluster), repository(stack)
    admin = PostgresAdminTenantRepository(stack.engine, stack.signer)

    def plan(code: str, desktops: int) -> None:
        admin.set_plan(staff.user, PlanDefinition(code, "P", True, None, desktops, None, True))
        admin.set_subscription(staff.user, SubscriptionChange(who.tenant, code, "active"))

    plan("one-desk", 1)
    one, two = stack.agent(who), stack.agent(who)
    first = stack.task(who, one, scope=SHOT)
    assert stack.claim(who, "w1") is not None
    repo.open(p, one, first.id, "e2b")
    waiting = stack.task(who, two, scope=SHOT)
    assert stack.claim(who, "w2") is None
    with pytest.raises(DesktopError, match="desktop_cap_reached"):
        repo.open(p, two, waiting.id, "e2b")
    repo.close(p, first.id, "task_ended")
    plan("no-desk", 0)
    claimed = stack.claim(who, "w2")  # claimed, so that it can fail with the reason
    assert claimed is not None and claimed.id == waiting.id
    with pytest.raises(DesktopError, match="desktops_not_enabled"):
        repo.open(p, two, waiting.id, "e2b")
