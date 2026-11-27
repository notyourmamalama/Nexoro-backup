# ruff: noqa: E501
"""Shared channels and per-agent permissions, agent identity (role, hierarchy, lifecycle) and the HTTP
surface including the public, signature-verified webhook. Offline, in-memory stores."""

import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from httpx import Response

from app.agents.models import AgentCreate, AgentLifecycle, AgentUpdate
from app.agents.service import AgentService
from app.api.client.agents import get_agent_repository
from app.api.client.tasks import get_task_service
from app.connectors.models import ExecutionStatus, InvokeRequest
from app.core.security.contracts import (
    PermissionDeniedError,
    TenantNotFoundError,
)
from app.skills.errors import ConflictError
from app.tasks.models import TaskCreate
from tests.rbac_support import TENANT_A, TENANT_B, World, build_world
from tests.test_agentmail import API, KEY, LIST, SEND, WEBHOOK_SECRET, Mail
from tests.test_connectors import MEMBER, OWNER, OWNER_B, VIEWER


@pytest.fixture
def m() -> Mail:
    return Mail()


def shared(m: Mail, address: str = "team@agentmail.to") -> tuple[Any, Any]:
    connection = m.connect()
    m.inbox(address)
    return connection, m.channels.provision(OWNER, connection.id, "team", "Team")


def staffed(m: Mail, connection: Any, name: str, tools: list[str]) -> tuple[UUID, UUID]:
    agent = m.agent(name=name)
    m.repo.add_grant(OWNER, connection.id, agent)
    return agent, m.skill(agent, tools)


# ---------------------------------------------------------------- shared channels


def test_a_shared_channel_gives_nobody_access_until_the_owner_assigns_agents(m: Mail) -> None:
    connection, channel = shared(m)
    assert channel.shared is True and m.channels.assignments(OWNER, channel_id=channel.id) == []
    agent, skill = staffed(m, connection, "reader", [LIST])
    m.script(f"{API}/inboxes/team%40agentmail.to/messages", {"messages": []})
    nothing = m.invoke(connection, agent, skill, LIST, {})
    assert (
        nothing.execution.status is ExecutionStatus.DENIED
        and nothing.execution.error_code == "no_channel"
    )
    for who in (MEMBER, VIEWER):
        with pytest.raises(PermissionDeniedError):
            m.channels.assign(who, channel.id, agent)
    m.channels.assign(OWNER, channel.id, agent)
    assert (
        m.invoke(connection, agent, skill, LIST, {}).execution.status is ExecutionStatus.SUCCEEDED
    )


def test_each_agent_on_a_shared_channel_has_its_own_send_permission(m: Mail) -> None:
    connection, channel = shared(m)
    m.script(f"{API}/inboxes/team%40agentmail.to/messages/send", {"message_id": "<s@x>"})
    reader, rs = staffed(m, connection, "reader", [SEND])
    writer, ws = staffed(m, connection, "writer", [SEND])
    m.channels.assign(OWNER, channel.id, reader)  # read only
    m.channels.assign(OWNER, channel.id, writer, can_send=True)
    body = {"to": ["jane@example.com"], "subject": "s", "text": "t"}
    denied = m.invoke(connection, reader, rs, SEND, body)
    assert denied.execution.error_code == "send_not_permitted" and denied.approval_id is None
    asked = m.invoke(connection, writer, ws, SEND, body)  # allowed to send, still needs a human
    assert asked.execution.status is ExecutionStatus.DENIED and asked.approval_id is not None
    assert not any(str(r.url).endswith("/messages/send") for r in m.api.requests)
    m.channels.set_send_permission(OWNER, channel.id, writer, False)  # revoked at once
    again = m.invoke(connection, writer, ws, SEND, body)
    assert again.execution.error_code == "send_not_permitted"
    with pytest.raises(PermissionDeniedError):
        m.channels.set_send_permission(MEMBER, channel.id, reader, True)


def test_unassigning_removes_access_and_a_dedicated_channel_cannot_be_shared_out(m: Mail) -> None:
    connection, channel = shared(m)
    agent, skill = staffed(m, connection, "a", [LIST])
    m.channels.assign(OWNER, channel.id, agent)
    m.channels.unassign(OWNER, channel.id, agent)
    assert m.invoke(connection, agent, skill, LIST, {}).execution.error_code == "no_channel"
    with pytest.raises(TenantNotFoundError):
        m.channels.unassign(OWNER, channel.id, agent)
    m.inbox("own@agentmail.to")
    own = m.channels.provision(OWNER, connection.id, "own", "Own", agent_id=agent)
    with pytest.raises(ConflictError):
        m.channels.assign(OWNER, own.id, m.agent(name="b"))
    with pytest.raises(ConflictError):  # a shared channel grants no one anything at creation
        m.channels.provision(OWNER, connection.id, "x", "X", can_send=True)


def test_an_agent_with_several_channels_must_name_one_and_cannot_name_anothers(m: Mail) -> None:
    connection, first = shared(m, "one@agentmail.to")
    m.inbox("two@agentmail.to")
    second = m.channels.provision(OWNER, connection.id, "two", "Two")
    m.inbox("three@agentmail.to")
    third = m.channels.provision(
        OWNER, connection.id, "three", "Three"
    )  # NOT assigned to the agent
    agent, skill = staffed(m, connection, "multi", [LIST])
    m.channels.assign(OWNER, first.id, agent)
    m.script(f"{API}/inboxes/one%40agentmail.to/messages", {"messages": []})
    m.script(f"{API}/inboxes/two%40agentmail.to/messages", {"messages": []})
    assert (
        m.invoke(connection, agent, skill, LIST, {}).execution.status is ExecutionStatus.SUCCEEDED
    )
    m.channels.assign(OWNER, second.id, agent)
    ambiguous = m.invoke(connection, agent, skill, LIST, {})
    assert ambiguous.execution.error_code == "channel_required"
    picked = m.invoke(connection, agent, skill, LIST, {"channel": "two@agentmail.to"})
    assert picked.execution.status is ExecutionStatus.SUCCEEDED
    assert str(m.calls("GET")[-1].url).startswith(f"{API}/inboxes/two%40")
    foreign = m.invoke(connection, agent, skill, LIST, {"channel": third.address})
    assert (
        foreign.execution.error_code == "no_channel"
    )  # another channel of the tenant, not this agent's


def test_a_channel_of_another_tenant_or_a_retired_agent_is_never_reachable(m: Mail) -> None:
    connection, channel = shared(m)
    agent, skill = staffed(m, connection, "temp", [LIST])
    m.channels.assign(OWNER, channel.id, agent)
    with pytest.raises(TenantNotFoundError):
        m.channels.assign(OWNER_B, channel.id, agent)
    with pytest.raises(TenantNotFoundError):
        m.channels.deactivate(OWNER_B, channel.id)
    task = m.tasks.create(OWNER, TaskCreate(title="t", agent_id=agent, tool_scope=[LIST]))
    AgentService(m.agents).update(OWNER, agent, AgentUpdate(lifecycle=AgentLifecycle.RETIRED))
    out = m.executor.invoke(  # a task queued before retirement still cannot use anything
        OWNER,
        InvokeRequest(
            tool_id=LIST,
            connection_id=connection.id,
            agent_id=agent,
            skill_id=skill,
            task_id=task.id,
            input={},
        ),
    )
    assert (
        out.execution.status is ExecutionStatus.DENIED
        and out.execution.error_code == "agent_disabled"
    )
    with pytest.raises(ConflictError):  # and no new task can be created for it
        m.invoke(connection, agent, skill, LIST, {})
    with pytest.raises(ConflictError):
        m.channels.assign(OWNER, channel.id, agent)


# ---------------------------------------------------------------- agent identity


def test_identity_attributes_are_set_by_the_owner_and_the_hierarchy_stays_a_tree(m: Mail) -> None:
    svc = AgentService(m.agents)
    lead = svc.create(
        OWNER, AgentCreate(name="Lead", instructions="x", coordinator=True, role="Lead")
    ).id
    desk = svc.create(
        OWNER, AgentCreate(name="Desk", instructions="x", role="Receptionist", parent_agent_id=lead)
    ).id
    assert (
        svc.get(OWNER, desk).parent_agent_id == lead and svc.get(OWNER, desk).role == "Receptionist"
    )
    with pytest.raises(PermissionDeniedError):  # members cannot place an agent in the hierarchy
        svc.create(MEMBER, AgentCreate(name="x", instructions="x", parent_agent_id=lead))
    assert (
        svc.update(MEMBER, desk, AgentUpdate(role="Front desk")).role == "Front desk"
    )  # a role is not privileged
    with pytest.raises(PermissionDeniedError):
        svc.update(MEMBER, desk, AgentUpdate(parent_agent_id=None))
    with pytest.raises(ConflictError):  # a cycle: Lead under its own report
        svc.update(OWNER, lead, AgentUpdate(parent_agent_id=desk))
    with pytest.raises(ConflictError):
        svc.update(OWNER, lead, AgentUpdate(parent_agent_id=lead))
    with pytest.raises(TenantNotFoundError):  # another tenant's agent cannot be a parent
        svc.update(OWNER, desk, AgentUpdate(parent_agent_id=UUID(int=5)))
    assert (
        svc.update(OWNER, desk, AgentUpdate(parent_agent_id=None)).parent_agent_id is None
    )  # back to top level


def test_retirement_is_owner_only_final_and_keeps_the_identity(m: Mail) -> None:
    svc = AgentService(m.agents)
    agent = svc.create(OWNER, AgentCreate(name="Temp", instructions="x")).id
    for who in (MEMBER, VIEWER):
        with pytest.raises(PermissionDeniedError):
            svc.update(who, agent, AgentUpdate(lifecycle=AgentLifecycle.RETIRED))
    retired = svc.update(OWNER, agent, AgentUpdate(lifecycle=AgentLifecycle.RETIRED))
    assert (
        retired.lifecycle is AgentLifecycle.RETIRED
        and retired.enabled is False
        and retired.id == agent
    )
    with pytest.raises(
        ConflictError
    ):  # nothing about a retired agent changes, it cannot be revived
        svc.update(OWNER, agent, AgentUpdate(enabled=True))
    with pytest.raises(ConflictError):
        svc.update(OWNER, agent, AgentUpdate(lifecycle=AgentLifecycle.ACTIVE))
    with pytest.raises(ConflictError):  # and it cannot become a parent
        svc.create(OWNER, AgentCreate(name="Child", instructions="x", parent_agent_id=agent))
    assert svc.get(OWNER, agent).id == agent  # the record and its history remain


# ---------------------------------------------------------------- HTTP


class Http:
    def __init__(self, m: Mail) -> None:
        self.m = m
        self.w: World = build_world()
        app = self.w.app
        from app.api.client.connectors import get_tool_registry  # noqa: F401

        app.dependency_overrides[get_agent_repository] = lambda: m.agents
        app.dependency_overrides[get_task_service] = lambda: m.tasks
        from app.api.client.skills import get_skill_repository

        app.dependency_overrides[get_skill_repository] = lambda: m.skills
        app.state.connector_repository = m.repo
        app.state.tool_registry = m.registry
        app.state.credential_cipher = m.cipher
        app.state.task_repository = m.task_repo
        app.state.channel_repository = m.chan_repo
        app.state.agent_repository = m.agents

    def send(
        self, method: str, path: str, user: str | None, body: object = None, tenant: UUID = TENANT_A
    ) -> Response:
        headers = {"Authorization": f"Bearer {self.w.tokens[user]}"} if user else {}
        r: Response = self.w.client.request(
            method, f"/api/v1/client/tenants/{tenant}{path}", headers=headers, json=body
        )
        return r


@pytest.fixture
def h(m: Mail) -> Http:
    return Http(m)


def test_http_owner_connects_a_key_provisions_a_channel_and_nothing_returns_the_key(
    h: Http,
) -> None:
    m = h.m
    m.inbox("bot@agentmail.to")
    body = {
        "connector_id": "agentmail",
        "label": "Support mail",
        "api_key": KEY,
        "webhook_base_url": "https://hooks.example.com",
    }
    for user, expected in (("member_a", 403), ("viewer_a", 403), (None, 401), ("owner_a", 201)):
        r = h.send("POST", "/connections/api-key", user, body)
        assert r.status_code == expected, (user, r.text)
    assert KEY not in r.text and r.json()["auth_type"] == "api_key"
    connection = r.json()["id"]
    agent = str(m.agent())
    made = h.send(
        "POST",
        "/channels",
        "owner_a",
        {"connection_id": connection, "username": "bot", "display_name": "Bot", "agent_id": agent},
    )
    assert (
        made.status_code == 201 and made.json()["shared"] is False and "credential" not in made.text
    )
    assert (
        h.send(
            "POST",
            "/channels",
            "member_a",
            {"connection_id": connection, "username": "bot", "display_name": "Bot"},
        ).status_code
        == 403
    )
    assert [c["id"] for c in h.send("GET", "/channels", "member_a").json()] == [made.json()["id"]]
    assert h.send("GET", "/channels", "viewer_a").status_code == 403
    assert h.send("GET", "/channels", "owner_a", tenant=TENANT_B).status_code in (
        403,
        404,
    )  # not a member there


def test_http_identity_view_assembles_the_agents_own_records(h: Http) -> None:
    m = h.m
    connection = m.connect()
    m.inbox("bot@agentmail.to")
    agent = m.agent()
    channel = m.channels.provision(
        OWNER, connection.id, "bot", "Bot", agent_id=agent, can_send=True
    )
    m.repo.add_grant(OWNER, connection.id, agent)
    m.skill(agent, [LIST, SEND])
    m.tasks.create(OWNER, TaskCreate(title="job", agent_id=agent))
    r = h.send("GET", f"/agents/{agent}/identity", "member_a")
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["id"], body["kind"], body["lifecycle"]) == (str(agent), "specialist", "active")
    assert [(c["channel_id"], c["can_send"], c["address"]) for c in body["channels"]] == [
        (str(channel.id), True, "bot@agentmail.to")
    ]
    assert body["connection_ids"] == [str(connection.id)]
    assert {t["tool_id"] for t in body["tools"]} == {LIST, SEND} and [
        t["title"] for t in body["recent_tasks"]
    ] == ["job"]
    assert h.send("GET", f"/agents/{agent}/identity", "viewer_a").status_code == 403
    assert h.send("GET", f"/agents/{agent}/identity", "owner_a", tenant=TENANT_B).status_code in (
        403,
        404,
    )


def test_http_webhook_is_signature_verified_idempotent_and_fails_closed(h: Http) -> None:
    m = h.m
    m.clock.current = datetime.now(UTC)  # the route verifies freshness against the real clock
    connection = m.connect()
    m.inbox("bot@agentmail.to")
    desk = m.agent()
    channel = m.channels.provision(OWNER, connection.id, "bot", "Bot", agent_id=desk)
    headers, body = m.delivery(connection.id, "bot@agentmail.to")
    url = f"/api/v1/webhooks/mail/{TENANT_A}/{connection.id}"
    h.w.app.state.tier_aliases = {"nano": "m", "worker": "m", "boss": "m"}

    def post(hd: dict[str, str], b: bytes) -> Response:
        r: Response = h.w.client.post(url, headers=hd, content=b)
        return r

    assert (
        post(headers, body).status_code == 503
    )  # no service identity configured: nothing is stored
    h.w.app.state.webhook_identities = lambda tenant: (
        m.service(TENANT_A) if tenant == TENANT_A else None
    )
    assert post(headers, body).status_code == 204
    assert post(headers, body).status_code == 204  # the provider's retry: acknowledged, stored once
    assert len(m.channels.events(OWNER, channel.id)) == 1
    [task] = m.tasks.list_tasks(OWNER, limit=10)  # the verified email became exactly ONE task ...
    assert (
        task.agent_id == desk and task.tool_scope == [] and task.tenant_id == TENANT_A
    )  # ... for the right agent
    [event] = m.channels.events(OWNER, channel.id)
    assert (event.status.value, event.task_id) == ("routed", task.id)
    wrong = m.service(TENANT_A)
    h.w.app.state.webhook_identities = lambda tenant: wrong if tenant == TENANT_B else None
    assert (
        h.w.client.post(
            f"/api/v1/webhooks/mail/{TENANT_B}/{connection.id}", headers=headers, content=body
        ).status_code
        == 401
    )  # an identity of ANOTHER tenant is refused
    h.w.app.state.webhook_identities = lambda tenant: (
        m.service(TENANT_A) if tenant == TENANT_A else None
    )
    assert post({**headers, "svix-signature": "v1,AAAA"}, body).status_code == 401
    assert post(headers, body + b" ").status_code == 401
    other = h.w.client.post(
        f"/api/v1/webhooks/mail/{TENANT_B}/{connection.id}", headers=headers, content=body
    )
    assert other.status_code == 401  # the same bare answer for an unknown tenant
    assert (
        h.w.client.post(
            "/api/v1/webhooks/mail/nope/also-nope", headers=headers, content=body
        ).status_code
        == 401
    )
    assert len(m.channels.events(OWNER, channel.id)) == 1
    assert json.loads(body)["event_id"] and WEBHOOK_SECRET not in other.text
