# ruff: noqa: E501, S101
"""The real ``POST /channels/{id}/sync`` route through the project's HTTP client and the REAL route
dependencies (task service, tool executor, connection service, channel service, draft planner); only the
stores are the in-memory ones and the provider is a scripted transport. Nothing can reach a mailbox or send."""

import threading
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import Response

from app.api.client.agents import get_agent_repository
from app.api.client.skills import get_skill_repository
from app.api.client.tasks import get_task_service
from app.comms.inbound import DRAFT_TOOL, DraftPlanner
from app.comms.models import EventStatus, NewChannel, NewChannelEvent
from app.tasks.models import TaskStatus
from tests.rbac_support import TENANT_A, TENANT_B, World, build_world
from tests.test_agentidentity import AID, DRAFT, MAIL, MESSAGE
from tests.test_connectors import OWNER
from tests.test_draft_planner import ALIASES, other, rig


class Http:
    def __init__(self, m: AID, aliases: dict[str, str] | None = None) -> None:
        self.m = m
        self.w: World = build_world()
        app = self.w.app
        app.dependency_overrides[get_agent_repository] = lambda: m.agents
        app.dependency_overrides[get_task_service] = lambda: m.tasks
        app.dependency_overrides[get_skill_repository] = lambda: m.skills
        app.state.connector_repository = m.repo
        app.state.tool_registry = m.registry
        app.state.credential_cipher = m.cipher
        app.state.task_repository = m.task_repo
        app.state.channel_repository = m.chan_repo
        app.state.agent_repository = m.agents
        app.state.skill_repository = m.skills
        app.state.tier_aliases = ALIASES if aliases is None else aliases

    def sync(self, channel: Any, user: str | None = "owner_a", tenant: UUID = TENANT_A) -> Response:
        headers = {"Authorization": f"Bearer {self.w.tokens[user]}"} if user else {}
        r: Response = self.w.client.post(
            f"/api/v1/client/tenants/{tenant}/channels/{channel.id}/sync", headers=headers
        )
        return r


@pytest.fixture
def m() -> AID:
    return AID()


def tasks_of(m: AID) -> list[Any]:
    return m.tasks.list_tasks(OWNER, limit=50)


def mailbox(m: AID, *messages: dict[str, Any]) -> None:
    m.script(f"{MAIL}/messages", {"items": list(messages) or [MESSAGE], "next_cursor": None})


def test_http_an_eligible_email_makes_exactly_one_pending_unassigned_task(m: AID) -> None:
    _, agent, box = rig(m)
    mailbox(m)
    r = Http(m).sync(box)
    assert r.status_code == 200, r.text
    assert r.json() == {
        "stored": 1,
        "duplicate": 0,
        "draft_tasks": 1,
        "draft_blocked": 0,
        "draft_dead": 0,
    }
    [task] = tasks_of(m)
    assert (
        task.status is TaskStatus.PENDING
        and task.agent_id is None
        and task.tool_scope == [DRAFT_TOOL]
    )
    assert task.input["intended_agent_id"] == str(agent)
    [step] = m.tasks.steps(OWNER, task.id)
    assert step.input["model"]["model"] == "alias-nano"
    assert not m.requests("/drafts") and not any("/send" in str(x.url) for x in m.api.requests)


def test_http_repeating_the_sync_creates_no_second_task(m: AID) -> None:
    _, _, box = rig(m)
    mailbox(m)
    h = Http(m)
    h.sync(box)
    again = h.sync(box)
    assert again.json() == {
        "stored": 0,
        "duplicate": 1,
        "draft_tasks": 0,
        "draft_blocked": 0,
        "draft_dead": 0,
    }
    assert len(tasks_of(m)) == 1


def test_http_a_different_email_gets_its_own_task(m: AID) -> None:
    _, _, box = rig(m)
    h = Http(m)
    mailbox(m)
    h.sync(box)
    mailbox(m, MESSAGE, other(2))
    assert h.sync(box).json()["draft_tasks"] == 1 and len(tasks_of(m)) == 2


def test_http_another_owners_events_are_untouched_and_keep_their_own_pipeline(m: AID) -> None:
    connection, _, box = rig(m)
    mail = m.chan_repo.insert_channel(
        OWNER,
        NewChannel(uuid4(), connection.id, box.kind, "agentmail", "ext-1", "a@agentmail.to", True),
    )
    m.chan_repo.insert_event(
        OWNER,
        NewChannelEvent(uuid4(), mail.id, "e1", "m1", "t1", "s@x.co", "Hi", "text", m.clock.now()),
    )
    mailbox(m)
    assert Http(m).sync(box).json()["draft_tasks"] == 1
    assert len(tasks_of(m)) == 1  # only the Agent Identity email was planned
    [theirs] = m.chan_repo.claim_pending(
        OWNER, "router-worker", 10, 120
    )  # the router still has its own
    assert theirs.channel_id == mail.id and theirs.status is EventStatus.RECEIVED


def test_http_a_missing_grant_blocks_and_adding_it_lets_the_next_sync_recover(m: AID) -> None:
    connection, agent, box = rig(m, grant=False)
    mailbox(m)
    h = Http(m)
    blocked = h.sync(box).json()
    assert blocked["draft_tasks"] == 0 and blocked["draft_blocked"] == 1 and tasks_of(m) == []
    [event] = m.channels.events(OWNER, box.id)
    assert (event.status, event.error_code) == (EventStatus.FAILED, "tool_unavailable")
    m.repo.add_grant(OWNER, connection.id, agent)
    healed = h.sync(box).json()
    assert healed["stored"] == 0 and healed["draft_tasks"] == 1 and healed["draft_blocked"] == 0
    assert (
        len(tasks_of(m)) == 1 and m.channels.events(OWNER, box.id)[0].status is EventStatus.ROUTED
    )


def test_http_a_missing_tier_alias_blocks_safely_and_nothing_is_guessed(m: AID) -> None:
    _, _, box = rig(m)
    mailbox(m)
    r = Http(m, aliases={"worker": "alias-worker", "boss": "alias-boss"}).sync(box)
    assert r.status_code == 200 and r.json()["draft_blocked"] == 1 and tasks_of(m) == []
    assert m.channels.events(OWNER, box.id)[0].error_code == "model_unconfigured"


def test_http_another_tenant_or_a_viewer_cannot_sync_or_plan(m: AID) -> None:
    _, _, box = rig(m)
    mailbox(m)
    h = Http(m)
    assert h.sync(box, None).status_code == 401
    assert h.sync(box, "viewer_a").status_code == 403
    assert h.sync(box, "outsider").status_code in (403, 404)
    assert h.sync(box, "owner_a", tenant=TENANT_B).status_code in (403, 404)  # not an owner there
    assert tasks_of(m) == [] and m.channels.events(OWNER, box.id) == []


def test_http_concurrent_syncs_make_one_task(m: AID) -> None:
    _, _, box = rig(m)
    mailbox(m)
    h = Http(m)
    codes: list[int] = []
    gate = threading.Barrier(3)

    def go() -> None:
        gate.wait()
        codes.append(h.sync(box).status_code)

    threads = [threading.Thread(target=go) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert codes == [200, 200, 200] and len(tasks_of(m)) == 1
    assert len(m.channels.events(OWNER, box.id)) == 1


def test_http_a_planner_failure_keeps_the_event_and_the_next_sync_recovers(
    m: AID, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, box = rig(m)
    mailbox(m)
    real = DraftPlanner.resolve
    broken = [True]

    def flaky(self: DraftPlanner, principal: Any, event: Any) -> Any:
        if broken[0]:
            raise RuntimeError("boom")
        return real(self, principal, event)

    monkeypatch.setattr(DraftPlanner, "resolve", flaky)
    h = Http(m)
    r = h.sync(box)
    assert r.status_code == 200 and r.json()["draft_blocked"] == 1 and tasks_of(m) == []
    [event] = m.channels.events(OWNER, box.id)  # the email was never lost
    assert (event.status, event.error_code) == (EventStatus.FAILED, "planner_error")
    broken[0] = False
    assert h.sync(box).json()["draft_tasks"] == 1 and len(tasks_of(m)) == 1


def test_http_nothing_can_send_and_sending_stays_off(m: AID) -> None:
    _, _, box = rig(m)
    mailbox(m, MESSAGE, other(2))
    Http(m).sync(box)
    assert all(t.tool_scope == [DRAFT_TOOL] and DRAFT in t.tool_scope for t in tasks_of(m))
    assert not any("/send" in str(x.url) for x in m.api.requests)
    [grant] = m.channels.assignments(OWNER, channel_id=box.id)
    assert grant.can_send is False


def assign(h: Http, task_id: UUID, agent: UUID) -> Response:
    r: Response = h.w.client.post(
        f"/api/v1/client/tenants/{TENANT_A}/tasks/{task_id}/assign",
        headers={"Authorization": f"Bearer {h.w.tokens['owner_a']}"},
        json={"agent_id": str(agent)},
    )
    return r


def test_http_assigning_to_a_different_agent_is_revalidated_but_the_intended_agent_is_not_blocked(
    m: AID,
) -> None:
    connection, agent, box = rig(m, "worker")
    mailbox(m)
    h = Http(m)
    h.sync(box)
    [task] = tasks_of(m)
    from app.agents.models import AgentCreate
    from app.agents.service import AgentService

    def agent_of(tier: str, *, skill: bool, grant: bool) -> UUID:
        made = (
            AgentService(m.agents)
            .create(
                OWNER,
                AgentCreate(name=f"x-{tier}", instructions="x", tier=tier),
            )
            .id
        )
        if skill:
            m.skill(made, [DRAFT])
        if grant:
            m.repo.add_grant(OWNER, connection.id, made)
        return made

    no_skill = agent_of("boss", skill=False, grant=True)
    no_grant = agent_of("boss", skill=True, grant=False)
    too_weak = agent_of("nano", skill=True, grant=True)
    for refused in (no_skill, no_grant, too_weak):
        assert assign(h, task.id, refused).status_code == 409
    still = m.tasks.get(OWNER, task.id)
    assert still.status is TaskStatus.PENDING and still.agent_id is None  # nothing moved
    qualified = agent_of("boss", skill=True, grant=True)
    assert assign(h, task.id, qualified).status_code == 409  # not on the task's channel yet
    m.chan_repo.assign(OWNER, box.id, qualified, False)
    assert assign(h, task.id, qualified).status_code == 200  # skill, grant and tier all revalidated
    assert (
        m.tasks.get(OWNER, task.id).agent_id == qualified
    )  # (the mailbox guard decides at run time)
    assert (
        assign(h, task.id, agent).status_code == 200
    )  # the intended agent: the explicit step works
    assert m.tasks.get(OWNER, task.id).agent_id == agent


# ---------------------------------------------------------------- the assignment guard fails closed


def planned_task(m: AID, h: Http, **rig_args: Any) -> tuple[Any, UUID, Any]:
    connection, agent, box = rig(m, **rig_args)
    mailbox(m)
    h.sync(box)
    [task] = tasks_of(m)
    return connection, agent, task


def qualified_agent(m: AID, connection: Any, name: str = "Qualified") -> UUID:
    from app.agents.models import AgentCreate
    from app.agents.service import AgentService

    made = (
        AgentService(m.agents)
        .create(OWNER, AgentCreate(name=name, instructions="x", tier="boss"))
        .id
    )
    m.skill(made, [DRAFT])
    m.repo.add_grant(OWNER, connection.id, made)
    return made


def test_http_without_the_executor_a_different_agent_is_refused_and_the_intended_one_is_not(
    m: AID,
) -> None:
    h = Http(m)
    connection, agent, task = planned_task(m, h)
    other_agent = qualified_agent(m, connection)
    m.chan_repo.assign(
        OWNER, m.chan_repo.list_channels(OWNER)[0].id, other_agent, False
    )  # on the channel
    del h.w.app.state.connector_repository  # connectors are not installed: no executor can be built
    assert assign(h, task.id, other_agent).status_code == 409  # grants cannot be checked: refused
    still = m.tasks.get(OWNER, task.id)
    assert still.status is TaskStatus.PENDING and still.agent_id is None
    assert (
        assign(h, task.id, agent).status_code == 200
    )  # the intended agent never needed the executor


def test_http_a_legacy_task_without_an_intended_agent_assigns_as_before(m: AID) -> None:
    from app.tasks.models import TaskCreate

    h = Http(m)
    connection, _, _ = planned_task(m, h)
    legacy = m.tasks.create(OWNER, TaskCreate(title="old", tool_scope=[DRAFT_TOOL]))
    del h.w.app.state.connector_repository
    assert assign(h, legacy.id, qualified_agent(m, connection)).status_code == 200


def test_http_a_different_agent_not_assigned_to_the_tasks_channel_is_refused_at_assignment(
    m: AID,
) -> None:
    h = Http(m)
    connection, agent, task = planned_task(m, h)
    outsider = qualified_agent(m, connection)  # skill, grant and tier: but not on the channel
    assert assign(h, task.id, outsider).status_code == 409
    after = m.tasks.get(OWNER, task.id)
    assert after.status is TaskStatus.PENDING and after.agent_id is None
    m.chan_repo.assign(OWNER, m.chan_repo.list_channels(OWNER)[0].id, outsider, False)
    assert assign(h, task.id, outsider).status_code == 200  # on the channel too: allowed
    assert assign(h, task.id, agent).status_code == 200


def test_http_without_a_channel_repository_a_different_agent_is_refused(m: AID) -> None:
    h = Http(m)
    connection, _, task = planned_task(m, h)
    member = qualified_agent(m, connection)
    del h.w.app.state.channel_repository  # the channel cannot be checked
    assert assign(h, task.id, member).status_code == 409
