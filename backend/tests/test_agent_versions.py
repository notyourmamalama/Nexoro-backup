# ruff: noqa: E501
"""Immutable agent versions (offline): creation and publication, immutability, the missing-version
rules, task pinning (creation, retry, delegation, assignment, runner context), tenant isolation,
concurrency and the API. In-memory stores; the SQL is reviewed in ``test_agent_versions_sql.py``."""

import threading
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.agents.models import AgentCreate, AgentUpdate, AgentVersion, AgentVersionCreate
from app.agents.service import AgentService
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError
from app.skills.errors import ConflictError
from app.tasks.models import Origin, TaskAssign, TaskStatus
from app.tasks.repository import NewTask
from tests.rbac_support import TENANT_A, TENANT_B
from tests.test_task_runner import HOOKS, TWO_STEPS, Rig
from tests.test_tasks import (
    MEMBER,
    OWNER,
    OWNER_B,
    VIEWER,
    Env,
    delegate,
    running_parent,
)

V2 = AgentVersionCreate(instructions="new work", publish=True)


@pytest.fixture
def env() -> Env:
    made = Env()
    made.w.app.state.agent_repository = (
        made.agents
    )  # the agent routes read the repository from here
    return made


@pytest.fixture
def svc(env: Env) -> AgentService:
    return AgentService(env.agents)


def unversioned(env: Env) -> Any:
    """An agent as it existed before versions: the row only, nothing published."""
    agent = env.agents.create(OWNER, AgentCreate(name="old", instructions="legacy"))
    del env.agents._versions[(TENANT_A, agent.id, 1)]  # what a pre-versioning agent looked like
    del env.agents._published[(TENANT_A, agent.id)]
    return agent


# ---------------------------------------------------------------------------- lifecycle


def test_a_new_agent_has_version_1_published_with_its_instructions(
    env: Env, svc: AgentService
) -> None:
    agent = svc.create(OWNER, AgentCreate(name="a", instructions="be brief"))
    current = svc.current_version(OWNER, agent.id)
    assert (current.version, current.instructions, current.agent_id) == (1, "be brief", agent.id)
    assert current.created_by == OWNER.user_id and [
        v.version for v in svc.list_versions(OWNER, agent.id)
    ] == [1]


def test_a_version_is_created_unpublished_until_it_is_published(
    env: Env, svc: AgentService
) -> None:
    agent = svc.create(OWNER, AgentCreate(name="a", instructions="one"))
    two = svc.create_version(OWNER, agent.id, AgentVersionCreate(instructions="two"))
    assert two.version == 2 and svc.current_version(OWNER, agent.id).version == 1  # not live yet
    assert svc.publish(OWNER, agent.id, 2).instructions == "two"
    assert svc.current_version(OWNER, agent.id).version == 2
    three = svc.create_version(
        OWNER, agent.id, AgentVersionCreate(instructions="three", publish=True)
    )
    assert (three.version, svc.current_version(OWNER, agent.id).version) == (3, 3)
    assert [v.instructions for v in svc.list_versions(OWNER, agent.id)] == [
        "one",
        "two",
        "three",
    ]  # history kept
    assert svc.get_version(OWNER, agent.id, 1).instructions == "one"


def test_publishing_an_older_version_is_a_rollback_that_keeps_every_version_and_is_idempotent(
    env: Env, svc: AgentService
) -> None:
    agent = svc.create(OWNER, AgentCreate(name="a", instructions="one"))
    svc.create_version(OWNER, agent.id, V2)
    svc.publish(OWNER, agent.id, 1)
    assert (
        svc.current_version(OWNER, agent.id).version == 1
        and len(svc.list_versions(OWNER, agent.id)) == 2
    )
    svc.publish(OWNER, agent.id, 1)
    assert env.agents._published[(TENANT_A, agent.id)] == [
        1,
        2,
        1,
    ]  # one record per change, none for a repeat


def test_a_version_without_instructions_snapshots_the_agents_current_instructions(
    env: Env, svc: AgentService
) -> None:
    agent = svc.create(OWNER, AgentCreate(name="a", instructions="one"))
    svc.update(OWNER, agent.id, AgentUpdate(instructions="edited draft"))
    assert (
        svc.get_version(OWNER, agent.id, 1).instructions == "one"
    )  # editing the agent changed no version
    assert svc.current_version(OWNER, agent.id).instructions == "one"  # nor what is live
    assert svc.create_version(OWNER, agent.id, AgentVersionCreate()).instructions == "edited draft"


def test_published_versions_cannot_be_changed(env: Env, svc: AgentService) -> None:
    agent = svc.create(OWNER, AgentCreate(name="a", instructions="one"))
    version = svc.get_version(OWNER, agent.id, 1)
    with pytest.raises(ValidationError):
        version.instructions = "tampered"  # type: ignore[misc]  # frozen
    for body in (
        {"version": 1},
        {"tenant_id": str(TENANT_B)},
        {"instructions": "x", "created_by": str(uuid4())},
    ):
        with pytest.raises(ValidationError):
            AgentVersionCreate.model_validate(body)  # nothing but instructions and publish
    assert not hasattr(env.agents, "update_version") and not hasattr(env.agents, "delete_version")
    assert AgentVersion.model_fields.keys() >= {"agent_id", "version", "instructions"}


# ---------------------------------------------------------------------------- missing and invalid


def test_an_agent_without_a_published_version_is_refused_not_given_another_one(
    env: Env, svc: AgentService
) -> None:
    old = unversioned(env)
    with pytest.raises(ConflictError):
        svc.current_version(OWNER, old.id)
    with pytest.raises(ConflictError):
        env.task(agent_id=old.id)  # no task is pinned to nothing, and none runs against the draft
    assert env.task().status is TaskStatus.PENDING  # a task without an agent is unaffected
    svc.create_version(
        OWNER, old.id, AgentVersionCreate(instructions="v1")
    )  # created, not published
    with pytest.raises(ConflictError):
        svc.current_version(OWNER, old.id)
    svc.publish(OWNER, old.id, 1)
    assert env.task(agent_id=old.id).agent_version == 1


def test_missing_agents_and_versions_are_404_and_viewers_cannot_write(
    env: Env, svc: AgentService
) -> None:
    agent = svc.create(OWNER, AgentCreate(name="a", instructions="one"))
    for call in (
        lambda: svc.create_version(OWNER, uuid4(), V2),
        lambda: svc.publish(OWNER, uuid4(), 1),
        lambda: svc.publish(OWNER, agent.id, 99),
        lambda: svc.get_version(OWNER, agent.id, 99),
        lambda: svc.get_version(OWNER, uuid4(), 1),
        lambda: svc.list_versions(OWNER, uuid4()),
        lambda: svc.current_version(OWNER, uuid4()),
    ):
        with pytest.raises(TenantNotFoundError):
            call()
    for call in (
        lambda: svc.create_version(VIEWER, agent.id, V2),
        lambda: svc.publish(VIEWER, agent.id, 1),
    ):
        with pytest.raises(PermissionDeniedError):
            call()
    assert (
        svc.get_version(VIEWER, agent.id, 1).version == 1
    )  # reading is open to members, as for agents
    assert svc.create_version(MEMBER, agent.id, AgentVersionCreate(instructions="m")).version == 2


def test_a_disabled_agent_keeps_its_versions_but_takes_no_new_tasks(
    env: Env, svc: AgentService
) -> None:
    agent = svc.create(OWNER, AgentCreate(name="a", instructions="one", enabled=False))
    assert svc.current_version(OWNER, agent.id).version == 1
    assert svc.create_version(OWNER, agent.id, V2).version == 2  # administration still works
    with pytest.raises(ConflictError):
        env.task(agent_id=agent.id)


# ---------------------------------------------------------------------------- tenants


def test_versions_are_tenant_isolated(env: Env, svc: AgentService) -> None:
    agent = svc.create(OWNER, AgentCreate(name="a", instructions="secret"))
    for call in (
        lambda: svc.get_version(OWNER_B, agent.id, 1),
        lambda: svc.list_versions(OWNER_B, agent.id),
        lambda: svc.current_version(OWNER_B, agent.id),
        lambda: svc.create_version(OWNER_B, agent.id, V2),
        lambda: svc.publish(OWNER_B, agent.id, 1),
    ):
        with pytest.raises(TenantNotFoundError):
            call()
    assert (
        env.agents.get_version(OWNER_B, agent.id, 1) is None
        and env.agents.current_version(OWNER_B, agent.id) is None
    )
    assert (
        env.agents.list_versions(OWNER_B, agent.id) == []
        and len(svc.list_versions(OWNER, agent.id)) == 1
    )


# ---------------------------------------------------------------------------- task pinning


def test_a_task_is_pinned_to_the_published_version_at_creation_and_keeps_it(
    env: Env, svc: AgentService
) -> None:
    agent = env.agent()
    first = env.task(agent_id=agent)
    svc.create_version(OWNER, agent, AgentVersionCreate(instructions="draft only"))  # unpublished
    assert env.task(agent_id=agent).agent_version == 1  # an unpublished version is never pinned
    svc.publish(OWNER, agent, 2)
    later = env.task(agent_id=agent)
    assert (first.agent_version, later.agent_version) == (1, 2)
    assert env.svc.get(OWNER, first.id).agent_version == 1  # the existing task did not move
    assert env.svc.resolve(OWNER, first.id).agent.instructions == "work"  # type: ignore[union-attr]
    assert env.svc.resolve(OWNER, later.id).agent.instructions == "draft only"  # type: ignore[union-attr]
    svc.publish(OWNER, agent, 1)  # a rollback moves nothing that exists either
    assert [env.svc.get(OWNER, t.id).agent_version for t in (first, later)] == [1, 2]


def test_a_task_without_an_agent_has_no_pin_and_assignment_pins_the_current_version(
    env: Env, svc: AgentService
) -> None:
    agent = env.agent()
    task = env.task()
    assert task.agent_id is None and task.agent_version is None
    assert env.svc.resolve(OWNER, task.id).agent is None
    svc.create_version(OWNER, agent, V2)
    assigned = env.svc.assign(OWNER, task.id, TaskAssign(agent_id=agent))
    assert assigned.agent_version == 2
    svc.create_version(OWNER, agent, AgentVersionCreate(instructions="three", publish=True))
    assert (
        env.svc.assign(OWNER, task.id, TaskAssign(agent_id=agent)).agent_version == 2
    )  # the same agent keeps its pin


def test_reassigning_pins_the_new_agents_current_version(env: Env, svc: AgentService) -> None:
    a, b = env.agent(), env.agent()
    svc.create_version(OWNER, b, V2)
    svc.create_version(OWNER, b, AgentVersionCreate(instructions="b3", publish=True))
    task = env.task(agent_id=a)
    assert task.agent_version == 1
    assert env.svc.assign(OWNER, task.id, TaskAssign(agent_id=b)).agent_version == 3
    unpublished = unversioned(env)
    with pytest.raises(ConflictError):
        env.svc.assign(OWNER, task.id, TaskAssign(agent_id=unpublished.id))
    assert env.svc.get(OWNER, task.id).agent_version == 3  # a refused assignment changed nothing


def test_a_retry_runs_against_the_original_pinned_version(env: Env, svc: AgentService) -> None:
    agent = env.agent()
    task = env.task(agent_id=agent, max_attempts=3, steps=[{"title": "a"}])
    claimed = env.svc.claim(OWNER, "w1")
    assert claimed is not None and claimed.agent_version == 1
    retrying = env.svc.fail(
        OWNER, task.id, attempt=1, worker="w1", error_code="x", error_message="m"
    )
    assert retrying.status is TaskStatus.RETRYING and retrying.agent_version == 1
    svc.create_version(OWNER, agent, V2)  # a new version goes live while the task waits
    env.clock.advance(seconds=31)
    again = env.svc.claim(OWNER, "w2")
    assert again is not None and again.id == task.id and again.attempts == 2
    assert again.agent_version == 1
    assert env.svc.resolve(OWNER, task.id).agent.instructions == "work"  # type: ignore[union-attr]


def test_delegated_tasks_are_pinned_to_the_targets_current_version_at_creation(
    env: Env, svc: AgentService
) -> None:
    a, b = env.agent(), env.agent()
    svc.create_version(OWNER, b, V2)
    parent = running_parent(env, a)
    child = delegate(env, parent, b)
    assert (child.agent_id, child.agent_version) == (b, 2) and env.svc.get(
        OWNER, parent.id
    ).agent_version == 1
    svc.create_version(OWNER, b, AgentVersionCreate(instructions="b3", publish=True))
    assert (
        env.svc.get(OWNER, child.id).agent_version == 2
    )  # the later publication does not reach it
    c = unversioned(env)
    with pytest.raises(ConflictError):
        delegate(env, parent, c.id)  # a delegate must have a published version too


def test_a_task_pinned_to_nothing_is_failed_by_the_claim_never_run_on_another_version(
    env: Env,
) -> None:
    agent = env.agent()
    legacy = env.repo.insert_task(OWNER, NewTask(
        id=uuid4(), title="old", description="", input={}, priority=50, status=TaskStatus.QUEUED,
        agent_id=agent, skill_id=None, skill_version=None, subject_ref=None, conversation_id=None,
        parent_task_id=None, delegated_by_agent_id=None, depth=0, origin=Origin.API, max_attempts=3,
        tool_scope=[], idempotency_key=None, request_hash=None,
    ), [])  # fmt: skip
    assert legacy.agent_version is None
    assert env.svc.claim(OWNER, "w1") is None  # not handed to a worker
    failed = env.svc.get(OWNER, legacy.id)
    assert (failed.status, failed.error_code) == (TaskStatus.FAILED, "agent_version_unavailable")
    with pytest.raises(TenantNotFoundError):  # and resolve refuses it as well
        env.svc.resolve(OWNER, legacy.id)


def test_the_task_runner_loads_the_pinned_version_into_its_context() -> None:
    HOOKS.clear()
    rig = Rig()
    from tests.test_connectors import OWNER as RIG_OWNER

    agents = AgentService(rig.env.agents)
    task = rig.task(TWO_STEPS(rig), skill_id=rig.skill, skill_version=1)
    agents.create_version(
        RIG_OWNER, rig.agent, AgentVersionCreate(instructions="after pin", publish=True)
    )
    report = rig.run()
    assert (
        report.outcome == "completed" and report.task_id == task.id and report.context is not None
    )
    pinned = report.context.agent
    assert (
        pinned is not None
        and (pinned.version, pinned.instructions) == (1, "x")
        and pinned.current is False
    )
    assert report.context.task.agent_version == 1
    fresh = rig.task(TWO_STEPS(rig), skill_id=rig.skill, skill_version=1)
    again = rig.run()
    assert (
        again.task_id == fresh.id and again.context is not None and again.context.agent is not None
    )
    assert (again.context.agent.version, again.context.agent.instructions) == (2, "after pin")


# ---------------------------------------------------------------------------- concurrency


def test_concurrent_version_creation_never_reuses_a_number(env: Env, svc: AgentService) -> None:
    agent = svc.create(OWNER, AgentCreate(name="a", instructions="one"))
    numbers: list[int] = []
    barrier = threading.Barrier(12)

    def go(i: int) -> None:
        barrier.wait()
        numbers.append(
            svc.create_version(OWNER, agent.id, AgentVersionCreate(instructions=f"v{i}")).version
        )

    threads = [threading.Thread(target=go, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(numbers) == list(range(2, 14)) and len(svc.list_versions(OWNER, agent.id)) == 13


def test_concurrent_publication_ends_on_exactly_one_current_version(
    env: Env, svc: AgentService
) -> None:
    agent = svc.create(OWNER, AgentCreate(name="a", instructions="one"))
    for n in range(2, 7):
        svc.create_version(OWNER, agent.id, AgentVersionCreate(instructions=f"v{n}"))
    barrier = threading.Barrier(6)
    errors: list[BaseException] = []

    def go(n: int) -> None:
        barrier.wait()
        try:
            svc.publish(OWNER, agent.id, n)
        except BaseException as error:  # noqa: BLE001
            errors.append(error)

    threads = [threading.Thread(target=go, args=(n,)) for n in range(1, 7)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    history = env.agents._published[(TENANT_A, agent.id)]
    assert errors == [] and svc.current_version(OWNER, agent.id).version == history[-1]
    assert all(
        history[i] != history[i + 1] for i in range(len(history) - 1)
    )  # no duplicate neighbours
    task = env.task(agent_id=agent.id)
    assert task.agent_version == history[-1]  # a task created now is pinned to the one that won


# ---------------------------------------------------------------------------- API


def test_the_api_creates_publishes_lists_and_reads_versions_with_the_usual_conventions(
    env: Env,
) -> None:
    agent = env.agent()
    base = f"/agents/{agent}/versions"
    listed = env.send("GET", TENANT_A, base, "owner_a")
    assert listed.status_code == 200 and [(v["version"], v["current"]) for v in listed.json()] == [
        (1, True)
    ]
    made = env.send("POST", TENANT_A, base, "member_a", {"instructions": "api two"})
    assert (
        made.status_code == 201 and made.json()["version"] == 2 and made.json()["current"] is False
    )
    assert "tenant_id" not in made.json() and "created_by" not in made.json()
    assert env.send("GET", TENANT_A, f"{base}/current", "owner_a").json()["version"] == 1
    published = env.send("POST", TENANT_A, f"{base}/2/publish", "owner_a")
    assert published.status_code == 200 and published.json()["current"] is True
    assert env.send("GET", TENANT_A, f"{base}/1", "viewer_a").json()["current"] is False
    assert (
        env.send("GET", TENANT_A, f"{base}/current", "viewer_a").json()["instructions"] == "api two"
    )
    both = env.send("POST", TENANT_A, base, "owner_a", {"instructions": "three", "publish": True})
    assert both.status_code == 201 and both.json()["current"] is True
    assert [
        (v["version"], v["current"]) for v in env.send("GET", TENANT_A, base, "owner_a").json()
    ] == [(1, False), (2, False), (3, True)]


def test_the_api_enforces_roles_isolation_and_strict_bodies(env: Env) -> None:
    agent = env.agent()
    base = f"/agents/{agent}/versions"
    assert env.send("POST", TENANT_A, base, "viewer_a", {"instructions": "x"}).status_code == 403
    assert env.send("POST", TENANT_A, f"{base}/1/publish", "viewer_a").status_code == 403
    assert env.send("GET", TENANT_A, base, None).status_code == 401
    for path in (
        base,
        f"{base}/1",
        f"{base}/current",
    ):  # viewer_a owns tenant B: the agent is not there
        assert env.send("GET", TENANT_B, path, "viewer_a").status_code == 404, path
    assert env.send("POST", TENANT_B, f"{base}/1/publish", "viewer_a").status_code == 404
    assert env.send("POST", TENANT_B, base, "viewer_a", {"instructions": "x"}).status_code == 404
    for bad in (
        {"version": 9},
        {"tenant_id": str(TENANT_B)},
        {"instructions": ""},
        {"instructions": "x" * 8001},
        {"publish": "maybe"},
    ):
        assert env.send("POST", TENANT_A, base, "owner_a", bad).status_code == 422, bad
    assert env.send("GET", TENANT_A, f"/agents/{uuid4()}/versions", "owner_a").status_code == 404
    assert env.send("GET", TENANT_A, "/agents/not-a-uuid/versions", "owner_a").status_code == 404
    assert env.send("GET", TENANT_A, f"{base}/99", "owner_a").status_code == 404
    assert env.send("POST", TENANT_A, f"{base}/99/publish", "owner_a").status_code == 404
    assert (
        env.send("PATCH", TENANT_A, f"{base}/1", "owner_a", {"instructions": "x"}).status_code
        == 405
    )  # no way to edit
    assert env.send("DELETE", TENANT_A, f"{base}/1", "owner_a").status_code == 405


def test_the_api_reports_a_missing_published_version_as_409_and_tasks_surface_their_pin(
    env: Env,
) -> None:
    old = unversioned(env)
    current = env.send("GET", TENANT_A, f"/agents/{old.id}/versions/current", "owner_a")
    assert current.status_code == 409 and current.json() == {"detail": "Conflict"}
    assert (
        env.send(
            "POST", TENANT_A, "/tasks", "owner_a", {"title": "t", "agent_id": str(old.id)}
        ).status_code
        == 409
    )
    agent = env.agent()
    created = env.send(
        "POST", TENANT_A, "/tasks", "owner_a", {"title": "t", "agent_id": str(agent)}
    )
    assert created.status_code == 201 and created.json()["agent_version"] == 1
    assert (
        env.send("GET", TENANT_A, f"/tasks/{created.json()['id']}", "owner_a").json()[
            "agent_version"
        ]
        == 1
    )
    assert (
        env.send("GET", TENANT_A, f"/agents/{agent}", "owner_a").json()["instructions"] == "work"
    )  # existing endpoints unchanged
