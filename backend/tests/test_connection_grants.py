"""Per-agent connection grants (SEC-T6, offline): deny by default, enforced on every invocation."""

from uuid import uuid4

import pytest

from app.connectors import gmail
from app.connectors.gmail import COMPOSE, READONLY
from app.connectors.models import ExecutionStatus
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError
from app.skills.errors import ConflictError
from app.tasks.models import TaskCreate
from app.tasks.service import TaskService
from tests.rbac_support import TENANT_A, TENANT_B
from tests.test_connectors import MEMBER, OWNER, OWNER_B, VIEWER, Env


@pytest.fixture
def env() -> Env:
    return Env()


def setup(env: Env, tools: tuple[str, ...] = ("gmail.search_messages",)) -> tuple:  # type: ignore[type-arg]
    connection = env.connect()
    agent = env.agent()
    skill = env.skill(agent, list(tools))
    env.gmail_ok()
    return connection, agent, skill


def test_same_tenant_and_enough_scopes_is_not_enough_without_a_grant(env: Env) -> None:
    connection, agent, skill = setup(env)
    result = env.invoke(connection.id, agent, skill, granted=False)
    assert (result.execution.status, result.execution.error_code) == (
        ExecutionStatus.DENIED,
        "connection_not_granted",
    )
    assert result.output is None and env.gmail_calls() == []  # no credential was opened
    assert [r for r in env.google.requests if str(r.url) == gmail.TOKEN_URL] == env.google.requests[
        :1
    ]
    assert env.repo._executions[-1].status is ExecutionStatus.DENIED  # and the refusal is recorded


def test_a_granted_agent_runs_and_the_grant_is_recorded_with_who_made_it(env: Env) -> None:
    connection, agent, skill = setup(env)
    grant = env.service.grant(OWNER, connection.id, agent)
    assert (grant.connection_id, grant.agent_id, grant.tenant_id) == (
        connection.id,
        agent,
        TENANT_A,
    )
    assert grant.granted_by == OWNER.user_id
    result = env.invoke(connection.id, agent, skill, granted=False)
    assert result.execution.status is ExecutionStatus.SUCCEEDED and result.output is not None


def test_a_grant_is_for_one_agent_and_one_connection_only(env: Env) -> None:
    first = env.connect()
    second = env.connect()
    allowed, other = env.agent(), env.agent()
    skill_a = env.skill(allowed, ["gmail.search_messages"])
    skill_b = env.skill(other, ["gmail.search_messages"])
    env.gmail_ok()
    env.service.grant(OWNER, first.id, allowed)
    assert env.invoke(first.id, allowed, skill_a, granted=False).execution.status is (
        ExecutionStatus.SUCCEEDED
    )
    for connection, agent, skill in ((first.id, other, skill_b), (second.id, allowed, skill_a)):
        denied = env.invoke(connection, agent, skill, granted=False)
        assert denied.execution.error_code == "connection_not_granted"


def test_removing_a_grant_stops_the_very_next_call(env: Env) -> None:
    connection, agent, skill = setup(env)
    env.service.grant(OWNER, connection.id, agent)
    assert env.invoke(connection.id, agent, skill, granted=False).execution.status is (
        ExecutionStatus.SUCCEEDED
    )
    calls = len(env.gmail_calls())
    env.service.ungrant(OWNER, connection.id, agent)
    denied = env.invoke(connection.id, agent, skill, granted=False)
    assert denied.execution.error_code == "connection_not_granted"
    assert len(env.gmail_calls()) == calls  # nothing went out
    with pytest.raises(TenantNotFoundError):  # already gone
        env.service.ungrant(OWNER, connection.id, agent)


def test_a_grant_cannot_outlive_the_connection_it_is_for(env: Env) -> None:
    connection, agent, skill = setup(env)
    env.service.grant(OWNER, connection.id, agent)
    env.service.revoke(OWNER, connection.id)
    result = env.invoke(connection.id, agent, skill, granted=False)
    assert result.execution.error_code == "connection_unusable"  # revoked beats the old grant
    other = env.agent()
    with pytest.raises(ConflictError):
        env.service.grant(OWNER, connection.id, other)  # nothing new on a revoked connection
    env.service.ungrant(OWNER, connection.id, agent)  # but tidying up is allowed
    assert env.service.grants(OWNER, connection.id) == []


def test_a_disabled_agent_is_refused_even_with_a_grant(env: Env) -> None:
    connection, agent, skill = setup(env)
    env.service.grant(OWNER, connection.id, agent)
    from app.agents.models import AgentUpdate

    env.agents.update(OWNER, agent, AgentUpdate(enabled=False))
    result = env.invoke(connection.id, agent, skill, granted=False, scoped=False)
    assert result.execution.error_code == "agent_disabled" and env.gmail_calls() == []


def test_a_grant_does_not_bypass_skills_scopes_or_tasks(env: Env) -> None:
    connection = env.connect(scopes=[READONLY])
    agent = env.agent()
    skill = env.skill(agent, ["gmail.search_messages", "gmail.create_draft"])
    env.service.grant(OWNER, connection.id, agent)
    draft = {"to": ["a@example.com"], "subject": "s", "body": "b"}
    scopes = env.invoke(
        connection.id, agent, skill, tool="gmail.create_draft", args=draft, granted=False
    )
    assert scopes.execution.error_code == "insufficient_scopes"  # COMPOSE was never granted
    unpinned = env.invoke(connection.id, agent, uuid4(), granted=False)
    assert unpinned.execution.error_code == "skill_not_assigned"
    env.gmail_ok()
    tasks = TaskService(env.task_repo, env.agents, env.skills, None)  # type: ignore[arg-type]
    other_agent = env.agent()
    task = tasks.create(OWNER, TaskCreate(title="t", agent_id=other_agent))
    mismatch = env.invoke(connection.id, agent, skill, task=task.id, granted=False)
    assert mismatch.execution.error_code == "task_mismatch"


def test_other_tenants_cannot_grant_list_remove_or_borrow(env: Env) -> None:
    connection, agent, skill = setup(env)
    env.service.grant(OWNER, connection.id, agent)
    foreign_agent = env.agent(OWNER_B)
    with pytest.raises(TenantNotFoundError):  # their agent onto our connection
        env.service.grant(OWNER_B, connection.id, foreign_agent)
    with pytest.raises(TenantNotFoundError):  # our agent onto our connection, from their side
        env.service.grant(OWNER_B, connection.id, agent)
    with pytest.raises(TenantNotFoundError):
        env.service.grants(OWNER_B, connection.id)
    with pytest.raises(TenantNotFoundError):
        env.service.ungrant(OWNER_B, connection.id, agent)
    theirs = env.connect(OWNER_B)
    with pytest.raises(TenantNotFoundError):  # our agent onto their connection
        env.service.grant(OWNER_B, theirs.id, agent)
    with pytest.raises(TenantNotFoundError):  # ours onto theirs, from our side
        env.service.grant(OWNER, theirs.id, agent)
    with pytest.raises(TenantNotFoundError):  # a granted agent cannot reach a foreign connection
        env.invoke(theirs.id, agent, skill, granted=False)
    assert env.repo.list_grants(OWNER_B, connection_id=None, agent_id=None) == []
    assert len(env.service.grants(OWNER, connection.id)) == 1


def test_only_the_creator_or_an_owner_manages_grants_and_viewers_never(env: Env) -> None:
    by_member = env.connect(MEMBER)
    agent = env.agent()
    from app.core.security.contracts import TenantRole
    from tests.test_connectors import principal

    stranger = principal(TENANT_A, TenantRole.MEMBER, uuid4())
    for call in (
        lambda: env.service.grant(stranger, by_member.id, agent),
        lambda: env.service.grant(VIEWER, by_member.id, agent),
        lambda: env.service.grants(VIEWER, by_member.id),
    ):
        with pytest.raises(PermissionDeniedError):
            call()
    env.service.grant(MEMBER, by_member.id, agent)  # its creator
    with pytest.raises(PermissionDeniedError):
        env.service.ungrant(stranger, by_member.id, agent)
    env.service.ungrant(OWNER, by_member.id, agent)  # a tenant owner
    assert env.service.grants(MEMBER, by_member.id) == []


def test_the_grant_api_creates_lists_and_removes_with_generic_errors(env: Env) -> None:
    connection = env.connect()
    agent = env.agent()
    base = f"/connections/{connection.id}/grants"
    created = env.send("POST", TENANT_A, base, "owner_a", {"agent_id": str(agent)})
    assert created.status_code == 201
    body = created.json()
    assert body["agent_id"] == str(agent) and body["connection_id"] == str(connection.id)
    assert "tenant_id" not in body
    assert env.send("POST", TENANT_A, base, "owner_a", {"agent_id": str(agent)}).status_code == 409
    assert (
        env.send("POST", TENANT_A, base, "owner_a", {"agent_id": str(uuid4())}).status_code == 404
    )
    for bad in ({}, {"agent_id": "x"}, {"agent_id": str(agent), "tenant_id": str(TENANT_B)}):
        assert env.send("POST", TENANT_A, base, "owner_a", bad).status_code == 422
    assert [g["agent_id"] for g in env.send("GET", TENANT_A, base, "member_a").json()] == [
        str(agent)
    ]
    assert env.send("GET", TENANT_A, base, "viewer_a").status_code == 403
    assert env.send("GET", TENANT_A, base, None).status_code == 401
    assert env.send("GET", TENANT_B, base, "viewer_a").status_code == 404  # tenant B's owner
    assert env.send("DELETE", TENANT_B, f"{base}/{agent}", "viewer_a").status_code == 404
    assert (
        env.send("DELETE", TENANT_A, f"{base}/{agent}", "member_a").status_code == 403
    )  # not creator
    assert env.send("DELETE", TENANT_A, f"{base}/{agent}", "owner_a").status_code == 204
    assert env.send("DELETE", TENANT_A, f"{base}/{agent}", "owner_a").status_code == 404
    assert env.send("GET", TENANT_A, base, "owner_a").json() == []


def test_the_agent_tool_view_shows_not_granted_until_a_grant_exists(env: Env) -> None:
    connection, agent, _ = setup(env, ("gmail.search_messages", "gmail.create_draft"))
    view = {
        t["tool_id"]: t
        for t in env.send("GET", TENANT_A, f"/agents/{agent}/tools", "owner_a").json()
    }
    assert {t["reason"] for t in view.values()} == {"connection_not_granted"}
    env.service.grant(OWNER, connection.id, agent)
    view = {
        t["tool_id"]: t
        for t in env.send("GET", TENANT_A, f"/agents/{agent}/tools", "owner_a").json()
    }
    assert view["gmail.search_messages"]["available"] is True
    assert view["gmail.search_messages"]["connection_ids"] == [str(connection.id)]
    assert COMPOSE in connection.scopes and view["gmail.create_draft"]["available"] is True
