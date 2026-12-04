# ruff: noqa: E501, S101
"""S4-T21, offline: the two narrow service-only paths a viewer-only worker identity gets, and nothing else.

1. ``ChannelService.pull_for_service``: pull ONE active Agent Identity mailbox of the service identity's OWN tenant.
2. ``TaskService.create_pending_for_connector``: an agent-less PENDING task whose tool scope is exactly
   ``agentidentity.create_draft`` (a person must still assign it; nothing can claim it before).

The identity stays a viewer: the general manage checks are untouched (tests below prove they still refuse)."""

from typing import Any
from uuid import uuid4

import pytest

from app.comms.inbound import DRAFT_TOOL, DraftSweep
from app.comms.models import EventStatus, NewChannel
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError
from app.skills.errors import ConflictError
from app.tasks.models import Origin, StepCreate, TaskAssign, TaskStatus
from tests.inbound_support import SERVICE_A, SERVICE_B
from tests.rbac_support import TENANT_A, TENANT_B
from tests.test_agentidentity import AID, MAIL, MESSAGE
from tests.test_connectors import OWNER, OWNER_B, VIEWER
from tests.test_draft_planner import planner, rig, tasks_of, the_event


@pytest.fixture
def m() -> AID:
    return AID()


def service(m: AID, tenant: Any = TENANT_A, user: Any = SERVICE_A) -> Any:
    return m.directory.service(tenant, user)  # a VIEWER, resolved through the identity rules


def messages(m: AID) -> None:
    m.script(f"{MAIL}/messages", {"items": [MESSAGE], "next_cursor": None})


def spec(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "title": "Draft a reply",
        "description": "d",
        "input": {"inbound": {"event_id": str(uuid4())}},
        "steps": [StepCreate(title="s", input={"model": {"model": "nano", "prompt": "p"}})],
        "idempotency_key": f"email-draft:{uuid4()}",
        "tool_scope": [DRAFT_TOOL],
    }
    return {**base, **over}


# ---------------------------------------------------------------- 1. the mailbox pull


def test_a_viewer_service_identity_pulls_its_own_tenants_agent_identity_mailbox(m: AID) -> None:
    _, _, box = rig(m)
    messages(m)
    svc = service(m)
    assert svc.principal.tenant.role.value == "viewer"
    assert m.channels.pull_for_service(svc, box.id) == {"stored": 1, "duplicate": 0}
    assert m.channels.pull_for_service(svc, box.id) == {"stored": 0, "duplicate": 1}  # idempotent
    assert (
        the_event(m, box).status is EventStatus.RECEIVED
        and len(m.requests("/messages", "GET")) == 2
    )


def test_the_pull_refuses_another_tenants_channel_a_router_channel_an_inactive_one_and_a_plain_principal(
    m: AID,
) -> None:
    connection, _, box = rig(m)
    messages(m)
    # another tenant's service identity sees this channel as absent: nothing reaches the provider
    other = service(m, TENANT_B, SERVICE_B)
    with pytest.raises(TenantNotFoundError):
        m.channels.pull_for_service(other, box.id)
    # a channel owned by the router (another provider) is not the planner's to pull
    mail = m.chan_repo.insert_channel(
        OWNER,
        NewChannel(uuid4(), connection.id, box.kind, "agentmail", "ext-1", "a@agentmail.to", True),
    )
    with pytest.raises(PermissionDeniedError):
        m.channels.pull_for_service(service(m), mail.id)
    # an inactive channel is not pulled
    m.channels.deactivate(OWNER, box.id)
    with pytest.raises(ConflictError):
        m.channels.pull_for_service(service(m), box.id)
    # only a verified service identity may call it, never a bare principal of any role
    with pytest.raises(TypeError):
        m.channels.pull_for_service(VIEWER, box.id)  # type: ignore[arg-type]
    assert m.requests("/messages", "GET") == []  # not one request left in any refused case


def test_the_general_sync_is_still_manage_only_for_a_viewer(m: AID) -> None:
    _, _, box = rig(m)
    with pytest.raises(PermissionDeniedError):
        m.channels.sync_inbound(
            VIEWER, box.id
        )  # the viewer gained nothing outside the service path


# ---------------------------------------------------------------- 2. the pending draft task


def test_a_service_identity_creates_an_agent_less_pending_draft_task_nobody_can_claim(
    m: AID,
) -> None:
    svc = service(m)
    task = m.tasks.create_pending_for_connector(svc, **spec())
    assert (task.status, task.agent_id, task.origin) == (TaskStatus.PENDING, None, Origin.CONNECTOR)
    assert task.tool_scope == [DRAFT_TOOL] and task.skill_id is None and task.attempts == 0
    assert m.tasks.claim(OWNER, "w", 60) is None  # no worker can take an agent-less task


def test_it_is_idempotent_by_key_and_a_human_still_has_to_assign_it(m: AID) -> None:
    svc = service(m)
    one = spec()
    first = m.tasks.create_pending_for_connector(svc, **one)
    assert (
        m.tasks.create_pending_for_connector(svc, **one).id == first.id
    )  # the same key, the same task
    assert m.tasks.get(OWNER, first.id).status is TaskStatus.PENDING
    with pytest.raises(PermissionDeniedError):
        m.tasks.assign(VIEWER, first.id, TaskAssign(agent_id=uuid4()))  # a viewer cannot assign it


@pytest.mark.parametrize(
    "scope",
    [
        [],
        ["agentidentity.send_message"],
        ["agentidentity.create_draft", "agentidentity.send_message"],
        ["agentmail.send_message"],
        ["anything.else"],
    ],
)
def test_any_tool_scope_other_than_exactly_the_draft_tool_is_refused(
    m: AID, scope: list[str]
) -> None:
    with pytest.raises(PermissionDeniedError):
        m.tasks.create_pending_for_connector(service(m), **spec(tool_scope=scope))
    assert (
        m.task_repo.list_tasks(OWNER, status=None, agent_id=None, parent_task_id=None, limit=10)
        == []
    )


def test_the_general_task_creation_is_still_manage_only_for_a_viewer(m: AID) -> None:
    from app.tasks.models import TaskCreate

    with pytest.raises(PermissionDeniedError):
        m.tasks.create(VIEWER, TaskCreate(title="x"))


# ---------------------------------------------------------------- 3. the planner through the service path


def test_a_denied_service_read_stops_the_planner_closed_and_marks_no_email(
    m: AID, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, box = rig(m)
    messages(m)
    svc = service(m)
    m.channels.pull_for_service(svc, box.id)
    before = the_event(m, box)

    def denied(*_: Any) -> Any:
        raise PermissionDeniedError

    monkeypatch.setattr(
        m.executor, "agent_tools_for_service", denied
    )  # e.g. a permission removed in a deployment
    with pytest.raises(PermissionDeniedError):
        planner(m).sweep(svc.principal, ignore_backoff=False, service=svc)
    assert (
        the_event(m, box) == before and tasks_of(m) == []
    )  # not blocked, not failed, not dead, not planned


def test_the_planner_run_as_a_service_identity_makes_the_same_pending_unassigned_task(
    m: AID,
) -> None:
    _, agent, box = rig(m)
    messages(m)
    svc = service(m)
    m.channels.pull_for_service(svc, box.id)
    assert planner(m).sweep(svc.principal, ignore_backoff=False, service=svc) == DraftSweep(
        routed=1
    )
    [task] = tasks_of(m)
    event = the_event(m, box)
    assert (task.status, task.agent_id, task.origin) == (TaskStatus.PENDING, None, Origin.CONNECTOR)
    assert task.idempotency_key == f"email-draft:{event.id}" and task.tool_scope == [DRAFT_TOOL]
    assert task.input["intended_agent_id"] == str(agent) and event.status is EventStatus.ROUTED


def test_a_human_assigns_the_service_made_task_and_it_then_drafts_once(m: AID) -> None:
    from tests.test_agentidentity_draft import CREATED, DRAFTS, executions, run

    _, agent, box = rig(m)
    messages(m)
    m.script(DRAFTS, CREATED, 201)
    svc = service(m)
    m.channels.pull_for_service(svc, box.id)
    planner(m).sweep(svc.principal, ignore_backoff=False, service=svc)
    [task] = tasks_of(m)
    run(m)  # an unassigned task is never run by the worker
    assert m.requests("/drafts", "POST") == []
    m.tasks.assign(OWNER, task.id, TaskAssign(agent_id=agent))  # the human decision
    run(m)
    assert (
        len(m.requests("/drafts", "POST")) == 1
        and m.tasks.get(OWNER, task.id).status is TaskStatus.COMPLETED
    )
    assert len(executions(m)) == 1


# ---------------------------------------------------------------- 4. agent_tools_for_service: a read-only availability check


def test_the_service_read_returns_exactly_what_the_managers_check_returns(m: AID) -> None:
    _, agent, _ = rig(m)
    svc = service(m)
    assert m.executor.agent_tools_for_service(svc, agent) == m.executor.agent_tools(OWNER, agent)
    [access] = m.executor.agent_tools_for_service(svc, agent)
    assert (access.tool_id, access.available, access.reason) == (DRAFT_TOOL, True, "ok")
    assert set(type(access).model_fields) == {
        "tool_id",
        "skill_id",
        "skill_version",
        "available",
        "reason",
        "connection_ids",
    }  # ids and words only


def test_a_missing_grant_a_missing_skill_and_a_missing_connection_are_reported_not_hidden(
    m: AID,
) -> None:
    _, agent, _ = rig(m, grant=False)  # no grant on the connection
    [access] = m.executor.agent_tools_for_service(service(m), agent)
    assert (access.available, access.reason, access.connection_ids) == (
        False,
        "connection_not_granted",
        [],
    )


def test_an_agent_with_no_skill_names_no_tool(m: AID) -> None:
    _, agent, _ = rig(m, skill=False)
    assert m.executor.agent_tools_for_service(service(m), agent) == []


def test_a_tool_the_registry_does_not_know_or_that_is_disabled_is_denied(
    m: AID, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, agent, _ = rig(m)
    tool = m.registry.tool(DRAFT_TOOL)
    assert tool is not None
    monkeypatch.setattr(
        m.registry,
        "tool",
        lambda name: tool.model_copy(update={"enabled": False}) if name == DRAFT_TOOL else None,
    )
    [access] = m.executor.agent_tools_for_service(service(m), agent)
    assert (access.available, access.reason) == (False, "tool_disabled")
    monkeypatch.setattr(m.registry, "tool", lambda name: None)
    [gone] = m.executor.agent_tools_for_service(service(m), agent)
    assert (gone.available, gone.reason) == (False, "tool_not_registered")


def test_a_due_expiry_is_not_live_and_the_read_never_writes_it(m: AID) -> None:
    from datetime import timedelta

    connection, agent, _ = rig(m)
    key = (connection.tenant_id, connection.id)
    m.repo._connections[key] = connection.model_copy(
        update={"expires_at": m.clock.now() - timedelta(seconds=1)}
    )
    [access] = m.executor.agent_tools_for_service(service(m), agent)
    assert (access.available, access.reason) == (
        False,
        "no_connection",
    )  # an expired connection is not usable
    assert (
        m.repo._connections[key].status.value == "active"
    )  # but the viewer's READ did not persist an expiry or wipe anything
    assert m.repo._connections[key].expires_at is not None


def test_only_a_verified_service_identity_may_ask_and_never_for_another_tenants_agent(
    m: AID,
) -> None:
    _, agent, _ = rig(m)
    for bare in (VIEWER, OWNER, OWNER_B):  # a bare principal of any role is not a service identity
        with pytest.raises(TypeError):
            m.executor.agent_tools_for_service(bare, agent)  # type: ignore[arg-type]
    with pytest.raises(
        TenantNotFoundError
    ):  # tenant B's service identity cannot see tenant A's agent
        m.executor.agent_tools_for_service(service(m, TENANT_B, SERVICE_B), agent)


def test_the_manage_check_still_refuses_a_viewer_and_reading_grants_gives_no_authority_to_run_a_tool(
    m: AID,
) -> None:
    from app.connectors.models import InvokeRequest

    connection, agent, box = rig(m)
    svc = service(m)
    with pytest.raises(PermissionDeniedError):
        m.executor.agent_tools(svc.principal, agent)  # the general check is unchanged
    [access] = m.executor.agent_tools_for_service(svc, agent)
    task = m.tasks.create(
        OWNER,
        __import__("app.tasks.models", fromlist=["TaskCreate"]).TaskCreate(
            title="t", agent_id=agent, tool_scope=[DRAFT_TOOL]
        ),
    )
    request = InvokeRequest(
        tool_id=DRAFT_TOOL,
        connection_id=access.connection_ids[0],
        agent_id=agent,
        skill_id=access.skill_id,
        task_id=task.id,
        input={"to": ["a@b.co"], "subject": "s", "text": "t"},
    )
    try:
        result = m.executor.invoke(svc.principal, request)
    except (PermissionDeniedError, TenantNotFoundError):
        pass  # refused outright
    else:
        assert (
            result.execution.status.value != "succeeded"
        )  # never executed on the strength of a read
    assert m.requests("/drafts", "POST") == [] and not [
        r for r in m.api.requests if "/send" in str(r.url)
    ]
