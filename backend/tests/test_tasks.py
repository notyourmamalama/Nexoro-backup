# ruff: noqa: E501
"""Task orchestration (offline): lifecycle, steps, delegation, reliability, events, references and
authorization, against the in-memory repository. The in-memory claim is serialized by a lock that
stands in for PostgreSQL's row locks; the real SQL is reviewed in ``test_tasks_sql.py`` and
``test_tasks_postgres.py``."""

import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import Response

from app.agents.models import AgentCreate, AgentUpdate
from app.agents.repository import InMemoryAgentRepository
from app.agents.service import AgentService
from app.api.client.tasks import get_task_service
from app.core.security.contracts import (
    PermissionDeniedError,
    TenantNotFoundError,
    TenantPrincipal,
    TenantRole,
    TenantScope,
)
from app.memory.models import ConversationCreate, MemoryCreate, MessageCreate
from app.memory.repository import InMemoryRepository as InMemoryMemoryRepository
from app.memory.service import MemoryService
from app.skills.errors import ConflictError
from app.skills.models import SkillCreate, SkillUpdate, SkillVersionCreate
from app.skills.repository import InMemoryRepository as InMemorySkillRepository
from app.tasks.models import (
    ALLOWED,
    TERMINAL,
    DelegateCreate,
    EventType,
    StepStatus,
    TaskAssign,
    TaskCancel,
    TaskCreate,
    TaskStatus,
    can_move,
)
from app.tasks.repository import InMemoryRepository, NewTask
from app.tasks.service import TaskService
from tests.rbac_support import (
    MISSING_TENANT,
    TENANT_A,
    TENANT_B,
    USER_ID,
    World,
    build_world,
)

MEMBER_A = UUID("00000000-0000-4000-8000-000000000011")
VIEWER_A = UUID("00000000-0000-4000-8000-000000000012")
CONTRACT = {"type": "object", "properties": {"q": {"type": "string"}}}


def principal(tenant: UUID, role: TenantRole, user: UUID = USER_ID) -> TenantPrincipal:
    return TenantPrincipal(user_id=user, tenant=TenantScope(tenant, role))


OWNER = principal(TENANT_A, TenantRole.OWNER)
MEMBER = principal(TENANT_A, TenantRole.MEMBER, MEMBER_A)
VIEWER = principal(TENANT_A, TenantRole.VIEWER, VIEWER_A)
OWNER_B = principal(TENANT_B, TenantRole.OWNER, VIEWER_A)  # viewer_a OWNS tenant B


class Clock:
    def __init__(self) -> None:
        self.current = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.current

    def advance(self, **delta: float) -> None:
        self.current += timedelta(**delta)


class Env:
    def __init__(self) -> None:
        self.clock = Clock()
        self.w: World = build_world()
        self.agents = InMemoryAgentRepository(self.clock.now)
        self.skills = InMemorySkillRepository(self.clock.now)
        self.memory_repo = InMemoryMemoryRepository(self.clock.now)
        self.repo = InMemoryRepository(self.clock.now)
        self.memory = MemoryService(self.memory_repo, self.agents, self.clock.now)
        self.svc = TaskService(self.repo, self.agents, self.skills, self.memory)
        self.w.app.dependency_overrides[get_task_service] = lambda: self.svc
        self.w.memberships.add(MEMBER_A, TENANT_B, TenantRole.MEMBER)
        self.w.memberships.add(VIEWER_A, TENANT_B, TenantRole.OWNER)

    def agent(self, who: TenantPrincipal = OWNER, *, enabled: bool = True) -> UUID:
        return (
            AgentService(self.agents)
            .create(who, AgentCreate(name="agent", instructions="work", enabled=enabled))
            .id
        )

    def task(self, who: TenantPrincipal = OWNER, **fields: Any) -> Any:
        return self.svc.create(who, TaskCreate(title="job", **fields))

    def send(
        self, method: str, tenant: UUID | str, path: str, user: str | None, body: object = None
    ) -> Response:
        headers = {"Authorization": f"Bearer {self.w.tokens[user]}"} if user else {}
        url = f"/api/v1/client/tenants/{tenant}{path}"
        response: Response = self.w.client.request(method, url, headers=headers, json=body)
        return response

    def events(self, task_id: UUID, who: TenantPrincipal = OWNER) -> list[str]:
        return [e.type.value for e in self.svc.events(who, task_id)]


@pytest.fixture
def env() -> Env:
    return Env()


def run_to_completion(env: Env, task_id: UUID, worker: str = "w1") -> Any:
    claimed = env.svc.claim(OWNER, worker)
    assert claimed is not None and claimed.id == task_id
    for step in env.svc.steps(OWNER, task_id):
        env.svc.start_step(OWNER, task_id, step.id, attempt=claimed.attempts, worker=worker)
        env.svc.complete_step(
            OWNER, task_id, step.id, attempt=claimed.attempts, worker=worker, output={"ok": True}
        )
    return env.svc.complete(
        OWNER, task_id, attempt=claimed.attempts, worker=worker, output={"done": 1}
    )


# ---------------------------------------------------------------------------- lifecycle


def test_a_task_with_an_agent_is_queued_and_without_one_pending(env: Env) -> None:
    agent = env.agent()
    body = {"title": "Write report", "description": "d", "input": {"a": 1}, "priority": 70}
    queued = env.send("POST", TENANT_A, "/tasks", "owner_a", {**body, "agent_id": str(agent)})
    pending = env.send("POST", TENANT_A, "/tasks", "member_a", body)
    assert queued.status_code == pending.status_code == 201
    assert (queued.json()["status"], pending.json()["status"]) == ("queued", "pending")
    assert queued.json()["input"] == {"a": 1} and queued.json()["max_attempts"] == 3
    assert "tenant_id" not in queued.json() and "claimed_by" not in queued.json()
    assert env.events(UUID(queued.json()["id"])) == ["task.created", "task.assigned", "task.queued"]
    assert env.events(UUID(pending.json()["id"])) == ["task.created"]


def test_the_happy_path_pending_queued_running_completed_with_timestamps_and_events(
    env: Env,
) -> None:
    pending = env.task()
    assert pending.status is TaskStatus.PENDING and pending.started_at is None
    queued = env.svc.assign(OWNER, pending.id, TaskAssign(agent_id=env.agent()))
    assert queued.status is TaskStatus.QUEUED
    env.clock.advance(seconds=5)
    running = env.svc.claim(OWNER, "w1")
    assert running is not None and running.status is TaskStatus.RUNNING
    assert (running.attempts, running.claimed_by) == (1, "w1")
    assert running.started_at == env.clock.now() and running.completed_at is None
    env.clock.advance(seconds=5)
    done = env.svc.complete(OWNER, pending.id, attempt=1, worker="w1", output={"answer": 42})
    assert done.status is TaskStatus.COMPLETED and done.output == {"answer": 42}
    assert done.completed_at == env.clock.now() and done.claimed_by is None
    assert env.events(pending.id) == [
        "task.created",
        "task.assigned",
        "task.queued",
        "task.started",
        "task.completed",
    ]


def test_the_transition_table_has_no_exit_from_a_terminal_state_and_cancel_from_every_other() -> (
    None
):
    assert all(not ALLOWED[s] for s in TERMINAL)
    assert all(can_move(s, TaskStatus.CANCELLED) for s in TaskStatus if s not in TERMINAL)
    assert not can_move(TaskStatus.PENDING, TaskStatus.RUNNING)  # must be queued first
    assert not can_move(TaskStatus.QUEUED, TaskStatus.COMPLETED)  # must run first
    assert not can_move(TaskStatus.RETRYING, TaskStatus.COMPLETED)
    assert can_move(TaskStatus.RUNNING, TaskStatus.RETRYING) and can_move(
        TaskStatus.RETRYING, TaskStatus.RUNNING
    )


def test_invalid_transitions_are_conflicts_and_change_nothing(env: Env) -> None:
    agent = env.agent()
    queued = env.task(agent_id=agent)
    with pytest.raises(ConflictError):  # queued -> completed: nobody holds it
        env.svc.complete(OWNER, queued.id, attempt=1, worker="w1", output={})
    with pytest.raises(ConflictError):  # queued -> failed
        env.svc.fail(OWNER, queued.id, attempt=1, worker="w1", error_code="x", error_message="m")
    done = run_to_completion(env, queued.id)
    refused: tuple[Callable[[], object], ...] = (
        lambda: env.svc.assign(OWNER, done.id, TaskAssign(agent_id=agent)),  # completed -> queued
        lambda: env.svc.cancel(OWNER, done.id, TaskCancel()),  # completed -> cancelled
        lambda: env.svc.complete(OWNER, done.id, attempt=1, worker="w1", output={}),
        lambda: env.svc.fail(
            OWNER, done.id, attempt=1, worker="w1", error_code="x", error_message="m"
        ),
    )
    for attempt in refused:
        with pytest.raises(ConflictError):
            attempt()
    assert env.svc.get(OWNER, done.id).status is TaskStatus.COMPLETED


def test_http_conflicts_use_the_generic_409_body(env: Env) -> None:
    task = env.task(agent_id=env.agent())
    assert env.send("POST", TENANT_A, f"/tasks/{task.id}/cancel", "owner_a").status_code == 200
    again = env.send("POST", TENANT_A, f"/tasks/{task.id}/cancel", "owner_a")
    assert again.status_code == 409 and again.json() == {"detail": "Conflict"}
    assign = env.send(
        "POST", TENANT_A, f"/tasks/{task.id}/assign", "owner_a", {"agent_id": str(env.agent())}
    )
    assert assign.status_code == 409 and assign.json() == {"detail": "Conflict"}


# ---------------------------------------------------------------------------- assignment


def test_assignment_queues_a_pending_task_and_can_move_a_queued_one(env: Env) -> None:
    first, second = env.agent(), env.agent()
    task = env.task()
    assigned = env.svc.assign(OWNER, task.id, TaskAssign(agent_id=first))
    assert (assigned.status, assigned.agent_id) == (TaskStatus.QUEUED, first)
    moved = env.svc.assign(OWNER, task.id, TaskAssign(agent_id=second))
    assert (moved.status, moved.agent_id) == (TaskStatus.QUEUED, second)
    assert env.events(task.id) == ["task.created", "task.assigned", "task.queued", "task.assigned"]
    running = env.svc.claim(OWNER, "w1")
    assert running is not None
    with pytest.raises(ConflictError):  # not moved under its worker
        env.svc.assign(OWNER, task.id, TaskAssign(agent_id=first))


def test_an_assignment_needs_an_existing_enabled_agent_of_the_same_tenant(env: Env) -> None:
    task = env.task()
    with pytest.raises(TenantNotFoundError):
        env.svc.assign(OWNER, task.id, TaskAssign(agent_id=uuid4()))
    with pytest.raises(TenantNotFoundError):  # an agent of another tenant looks like a missing one
        env.svc.assign(OWNER, task.id, TaskAssign(agent_id=env.agent(OWNER_B)))
    with pytest.raises(ConflictError):
        env.svc.assign(OWNER, task.id, TaskAssign(agent_id=env.agent(enabled=False)))
    assert env.svc.get(OWNER, task.id).status is TaskStatus.PENDING


def test_a_task_of_a_disabled_agent_is_failed_not_retried_and_the_next_one_is_claimed(
    env: Env,
) -> None:
    gone, ok = env.agent(), env.agent()
    first = env.task(agent_id=gone, priority=90)
    second = env.task(agent_id=ok, priority=10)
    env.agents.update(OWNER, gone, AgentUpdate(enabled=False))
    claimed = env.svc.claim(OWNER, "w1")
    assert claimed is not None and claimed.id == second.id
    failed = env.svc.get(OWNER, first.id)
    assert (failed.status, failed.error_code) == (TaskStatus.FAILED, "agent_unavailable")


# ---------------------------------------------------------------------------- steps


def test_steps_are_created_in_order_and_run_independently(env: Env) -> None:
    agent = env.agent()
    task = env.task(
        agent_id=agent,
        steps=[{"title": "fetch", "input": {"u": 1}}, {"title": "think"}, {"title": "write"}],
    )
    steps = env.svc.steps(OWNER, task.id)
    assert [(s.step_order, s.title, s.status) for s in steps] == [
        (1, "fetch", StepStatus.PENDING),
        (2, "think", StepStatus.PENDING),
        (3, "write", StepStatus.PENDING),
    ]
    claimed = env.svc.claim(OWNER, "w1")
    assert claimed is not None
    with pytest.raises(ConflictError):  # step 2 may not start before step 1 completed
        env.svc.start_step(OWNER, task.id, steps[1].id, attempt=1, worker="w1")
    started = env.svc.start_step(OWNER, task.id, steps[0].id, attempt=1, worker="w1")
    assert started.status is StepStatus.RUNNING and started.started_at == env.clock.now()
    with pytest.raises(ConflictError):  # already running
        env.svc.start_step(OWNER, task.id, steps[0].id, attempt=1, worker="w1")
    env.clock.advance(seconds=3)
    finished = env.svc.complete_step(
        OWNER, task.id, steps[0].id, attempt=1, worker="w1", output={"got": 1}
    )
    assert finished.status is StepStatus.COMPLETED and finished.output == {"got": 1}
    assert finished.completed_at == env.clock.now()
    assert [s.status for s in env.svc.steps(OWNER, task.id)] == [
        StepStatus.COMPLETED,
        StepStatus.PENDING,
        StepStatus.PENDING,
    ]
    with pytest.raises(ConflictError):  # a task is complete only when every step is
        env.svc.complete(OWNER, task.id, attempt=1, worker="w1", output={})


def test_a_failed_step_is_tracked_and_a_retry_resumes_after_the_completed_steps(env: Env) -> None:
    task = env.task(agent_id=env.agent(), steps=[{"title": "a"}, {"title": "b"}])
    one, two = env.svc.steps(OWNER, task.id)
    claimed = env.svc.claim(OWNER, "w1")
    assert claimed is not None
    env.svc.start_step(OWNER, task.id, one.id, attempt=1, worker="w1")
    env.svc.complete_step(OWNER, task.id, one.id, attempt=1, worker="w1", output={})
    env.svc.start_step(OWNER, task.id, two.id, attempt=1, worker="w1")
    failed_step = env.svc.fail_step(
        OWNER, task.id, two.id, attempt=1, worker="w1", error_code="boom", error_message="no"
    )
    assert (failed_step.status, failed_step.error_code) == (StepStatus.FAILED, "boom")
    retrying = env.svc.fail(
        OWNER, task.id, attempt=1, worker="w1", error_code="step_failed", error_message="b failed"
    )
    assert retrying.status is TaskStatus.RETRYING
    assert [s.status for s in env.svc.steps(OWNER, task.id)] == [
        StepStatus.COMPLETED,  # kept: the retry resumes after it
        StepStatus.PENDING,
    ]
    assert env.svc.steps(OWNER, task.id)[1].error_code is None
    env.clock.advance(seconds=31)
    assert env.svc.claim(OWNER, "w2") is not None
    assert env.events(task.id)[3:] == [
        "task.started",
        "step.started",
        "step.completed",
        "step.started",
        "step.failed",
        "task.retrying",
        "task.started",
    ]


def test_a_failed_task_closes_its_open_steps_and_cancel_closes_them_too(env: Env) -> None:
    failed = env.task(agent_id=env.agent(), max_attempts=1, steps=[{"title": "a"}, {"title": "b"}])
    env.svc.claim(OWNER, "w1")
    env.svc.fail(OWNER, failed.id, attempt=1, worker="w1", error_code="x", error_message="m")
    assert [s.status for s in env.svc.steps(OWNER, failed.id)] == [StepStatus.CANCELLED] * 2
    cancelled = env.task(agent_id=env.agent(), steps=[{"title": "a"}])
    env.svc.cancel(OWNER, cancelled.id, TaskCancel())
    assert [s.status for s in env.svc.steps(OWNER, cancelled.id)] == [StepStatus.CANCELLED]


def test_step_payloads_and_counts_are_bounded(env: Env) -> None:
    too_many = [{"title": f"s{i}"} for i in range(21)]
    huge = {"title": "x", "input": {"blob": "y" * 20_001}}
    for body in ({"steps": too_many}, {"steps": [huge]}, {"input": {"blob": "y" * 20_001}}):
        response = env.send("POST", TENANT_A, "/tasks", "owner_a", {"title": "t", **body})
        assert response.status_code == 422


# ---------------------------------------------------------------------------- delegation


def running_parent(env: Env, agent: UUID, **fields: Any) -> Any:
    parent = env.task(agent_id=agent, **fields)
    claimed = env.svc.claim(OWNER, "w-parent")
    assert claimed is not None and claimed.id == parent.id
    return claimed


def delegate(env: Env, parent: Any, to: UUID, who: TenantPrincipal = OWNER, **fields: Any) -> Any:
    return env.svc.delegate(who, parent.id, DelegateCreate(title="sub", agent_id=to, **fields))


def test_an_agent_delegates_a_child_task_to_another_agent_and_it_is_tracked(env: Env) -> None:
    a, b = env.agent(), env.agent()
    parent = running_parent(env, a)
    child = delegate(env, parent, b, input={"q": "x"})
    assert child.parent_task_id == parent.id and child.delegated_by_agent_id == a
    assert (child.agent_id, child.depth, child.origin.value) == (b, 1, "delegation")
    assert child.status is TaskStatus.QUEUED
    assert env.events(child.id) == ["task.created", "task.assigned", "task.queued"]
    parent_events = env.svc.events(OWNER, parent.id)
    assert [e.type for e in parent_events][-1] is EventType.DELEGATED
    assert parent_events[-1].data == {"child_task_id": str(child.id), "to_agent_id": str(b)}
    assert [t.id for t in env.svc.list_tasks(OWNER, parent_task_id=parent.id)] == [child.id]
    assert env.svc.get(OWNER, parent.id).status is TaskStatus.RUNNING  # history is untouched


def test_over_http_a_member_delegates_and_the_response_has_no_tenant(env: Env) -> None:
    a, b = env.agent(), env.agent()
    parent = running_parent(env, a)
    response = env.send(
        "POST",
        TENANT_A,
        f"/tasks/{parent.id}/delegate",
        "member_a",
        {"title": "sub", "agent_id": str(b)},
    )
    assert response.status_code == 201 and response.json()["parent_task_id"] == str(parent.id)
    assert "tenant_id" not in response.json()
    missing = env.send("POST", TENANT_A, f"/tasks/{parent.id}/delegate", "member_a", {"title": "s"})
    assert missing.status_code == 422  # delegation needs a target agent


def test_delegation_cycles_are_refused(env: Env) -> None:
    a, b, c = env.agent(), env.agent(), env.agent()
    root = running_parent(env, a)
    with pytest.raises(ConflictError):  # to itself: "another agent" is required
        delegate(env, root, a)
    child = delegate(env, root, b)
    child_running = env.svc.claim(OWNER, "w2")
    assert child_running is not None and child_running.id == child.id
    with pytest.raises(ConflictError):  # B -> A closes a cycle
        delegate(env, child_running, a)
    with pytest.raises(ConflictError):  # B -> B
        delegate(env, child_running, b)
    grandchild = delegate(env, child_running, c)
    assert grandchild.depth == 2
    with pytest.raises(ConflictError):  # moving the child back to an ancestor's agent
        env.svc.assign(OWNER, grandchild.id, TaskAssign(agent_id=a))
    with pytest.raises(ConflictError):
        env.svc.assign(OWNER, grandchild.id, TaskAssign(agent_id=b))


def test_the_delegation_depth_is_bounded(env: Env) -> None:
    agents = [env.agent() for _ in range(5)]
    current = running_parent(env, agents[0])
    for i in range(1, 4):
        child = delegate(env, current, agents[i])
        assert child.depth == i
        claimed = env.svc.claim(OWNER, f"w{i}")
        assert claimed is not None
        current = claimed
    with pytest.raises(ConflictError):
        delegate(env, current, agents[4])


def test_the_target_must_exist_be_enabled_and_belong_to_the_tenant(env: Env) -> None:
    parent = running_parent(env, env.agent())
    with pytest.raises(TenantNotFoundError):
        delegate(env, parent, uuid4())
    with pytest.raises(TenantNotFoundError):  # another tenant's agent
        delegate(env, parent, env.agent(OWNER_B))
    with pytest.raises(ConflictError):
        delegate(env, parent, env.agent(enabled=False))
    assert env.svc.list_tasks(OWNER, parent_task_id=parent.id) == []


def test_only_a_live_parent_with_an_agent_can_delegate(env: Env) -> None:
    other = env.agent()
    no_agent = env.task()
    with pytest.raises(ConflictError):
        delegate(env, no_agent, other)
    parent = running_parent(env, env.agent())
    env.svc.cancel(OWNER, parent.id, TaskCancel())
    with pytest.raises(ConflictError):
        delegate(env, parent, other)


def test_delegation_cannot_cross_tenants_or_widen_what_the_caller_may_do(env: Env) -> None:
    a, b = env.agent(), env.agent()
    parent = running_parent(env, a)
    with pytest.raises(TenantNotFoundError):  # tenant B's owner cannot reach tenant A's task
        env.svc.delegate(OWNER_B, parent.id, DelegateCreate(title="x", agent_id=env.agent(OWNER_B)))
    with pytest.raises(
        PermissionDeniedError
    ):  # a viewer cannot delegate, whatever the agent may do
        delegate(env, parent, b, who=VIEWER)
    assert env.svc.list_tasks(OWNER, parent_task_id=parent.id) == []


def test_a_delegated_skill_must_be_one_the_target_agent_holds(env: Env) -> None:
    a, b = env.agent(), env.agent()
    skill = env.skills.create_skill(OWNER, skill_body("S"))
    env.skills.assign(OWNER, b, skill.id, 1)
    parent = running_parent(env, a)
    with pytest.raises(ConflictError):
        delegate(env, parent, env.agent(), skill_id=skill.id, skill_version=1)
    child = delegate(env, parent, b, skill_id=skill.id, skill_version=1)
    assert (child.skill_id, child.skill_version) == (skill.id, 1)


def test_cancelling_a_parent_cancels_its_open_descendants_and_their_steps(env: Env) -> None:
    a, b, c = env.agent(), env.agent(), env.agent()
    parent = running_parent(env, a)
    child = delegate(env, parent, b, steps=[{"title": "s"}])
    claimed_child = env.svc.claim(OWNER, "w2")
    assert claimed_child is not None and claimed_child.id == child.id
    grandchild = delegate(env, claimed_child, c)
    sibling = delegate(env, parent, c)
    env.svc.cancel(OWNER, parent.id, TaskCancel(reason="stop"))
    for task_id in (parent.id, child.id, grandchild.id, sibling.id):
        assert env.svc.get(OWNER, task_id).status is TaskStatus.CANCELLED
    assert [s.status for s in env.svc.steps(OWNER, child.id)] == [StepStatus.CANCELLED]
    assert env.svc.events(OWNER, child.id)[-1].type is EventType.CANCELLED
    assert env.svc.claim(OWNER, "w5") is None  # nothing left to run
    with pytest.raises(ConflictError):  # the running parent's worker cannot write a result
        env.svc.complete(OWNER, parent.id, attempt=1, worker="w-parent", output={})


# ---------------------------------------------------------------------------- tenant isolation


def test_every_task_operation_on_another_tenants_task_is_a_not_found(env: Env) -> None:
    task = env.task(agent_id=env.agent(), steps=[{"title": "s"}])
    other_agent = env.agent(OWNER_B)
    for call in (
        lambda: env.svc.get(OWNER_B, task.id),
        lambda: env.svc.steps(OWNER_B, task.id),
        lambda: env.svc.events(OWNER_B, task.id),
        lambda: env.svc.resolve(OWNER_B, task.id),
        lambda: env.svc.assign(OWNER_B, task.id, TaskAssign(agent_id=other_agent)),
        lambda: env.svc.cancel(OWNER_B, task.id, TaskCancel()),
    ):
        with pytest.raises(TenantNotFoundError):
            call()
    assert env.svc.list_tasks(OWNER_B) == []
    assert env.svc.claim(OWNER_B, "w1") is None  # tenant B's worker never sees tenant A's work
    assert env.svc.get(OWNER, task.id).status is TaskStatus.QUEUED


def test_over_http_the_path_tenant_decides_and_a_foreign_id_is_404(env: Env) -> None:
    task = env.task(agent_id=env.agent())
    assert env.send("GET", TENANT_B, f"/tasks/{task.id}", "viewer_a").status_code == 404
    assert env.send("GET", TENANT_A, f"/tasks/{task.id}", "outsider").status_code == 404
    assert env.send("GET", MISSING_TENANT, "/tasks", "owner_a").status_code == 404
    assert env.send("GET", TENANT_A, "/tasks/not-a-uuid", "owner_a").status_code == 404
    assert env.send("GET", TENANT_B, "/tasks", "viewer_a").json() == []


def test_a_task_cannot_reference_another_tenants_agent_skill_or_conversation(env: Env) -> None:
    foreign_skill = env.skills.create_skill(OWNER_B, skill_body("S"))
    foreign_conversation = env.memory.create_conversation(OWNER_B, ConversationCreate())
    for fields in (
        {"agent_id": env.agent(OWNER_B)},
        {"skill_id": foreign_skill.id, "skill_version": 1},
        {"conversation_id": foreign_conversation.id},
    ):
        with pytest.raises(TenantNotFoundError):
            env.task(**fields)
    assert env.svc.list_tasks(OWNER) == []


def test_the_body_cannot_set_tenant_status_or_other_server_fields(env: Env) -> None:
    for extra in (
        {"tenant_id": str(TENANT_B)},
        {"status": "completed"},
        {"attempts": 0},
        {"parent_task_id": str(uuid4())},
        {"created_by": str(uuid4())},
    ):
        response = env.send("POST", TENANT_A, "/tasks", "owner_a", {"title": "t", **extra})
        assert response.status_code == 422, extra
    assert env.svc.list_tasks(OWNER) == []


# ---------------------------------------------------------------------------- reliability


def test_retries_back_off_and_stop_at_the_limit_with_the_failure_recorded(env: Env) -> None:
    task = env.task(agent_id=env.agent(), max_attempts=3)
    for attempt, delay in ((1, 30), (2, 60)):
        claimed = env.svc.claim(OWNER, "w1")
        assert claimed is not None and claimed.attempts == attempt
        retrying = env.svc.fail(
            OWNER, task.id, attempt=attempt, worker="w1", error_code="flaky", error_message="boom"
        )
        assert retrying.status is TaskStatus.RETRYING
        assert retrying.available_at == env.clock.now() + timedelta(seconds=delay)
        assert (retrying.error_code, retrying.error_message) == ("flaky", "boom")
        assert env.svc.claim(OWNER, "w2") is None  # not before the backoff has passed
        env.clock.advance(seconds=delay)
    last = env.svc.claim(OWNER, "w1")
    assert last is not None and last.attempts == 3
    final = env.svc.fail(
        OWNER, task.id, attempt=3, worker="w1", error_code="flaky", error_message="boom"
    )
    assert final.status is TaskStatus.FAILED and final.completed_at == env.clock.now()
    assert (final.error_code, final.attempts, final.max_attempts) == ("flaky", 3, 3)
    assert env.svc.claim(OWNER, "w1") is None
    assert env.events(task.id)[3:] == [
        "task.started",
        "task.retrying",
        "task.started",
        "task.retrying",
        "task.started",
        "task.failed",
    ]


def test_a_non_retryable_failure_ends_the_task_at_once(env: Env) -> None:
    task = env.task(agent_id=env.agent())
    env.svc.claim(OWNER, "w1")
    failed = env.svc.fail(
        OWNER,
        task.id,
        attempt=1,
        worker="w1",
        error_code="invalid",
        error_message="m",
        retryable=False,
    )
    assert failed.status is TaskStatus.FAILED and failed.attempts == 1


def test_the_retry_limit_and_error_text_are_bounded(env: Env) -> None:
    for fields in ({"max_attempts": 0}, {"max_attempts": 11}, {"priority": 101}, {"priority": -1}):
        response = env.send("POST", TENANT_A, "/tasks", "owner_a", {"title": "t", **fields})
        assert response.status_code == 422


def test_a_stale_or_duplicate_worker_cannot_write_a_result(env: Env) -> None:
    task = env.task(agent_id=env.agent(), max_attempts=3, steps=[{"title": "s"}])
    first = env.svc.claim(OWNER, "w1", lease_seconds=60)
    assert first is not None
    step = env.svc.steps(OWNER, task.id)[0]
    env.clock.advance(seconds=61)  # w1 goes silent; its claim lapses and w2 takes over
    second = env.svc.claim(OWNER, "w2")
    assert second is not None and second.attempts == 2
    assert [e for e in env.events(task.id) if e == "task.retrying"] == ["task.retrying"]
    stale_calls: tuple[Callable[[], object], ...] = (
        lambda: env.svc.complete(OWNER, task.id, attempt=1, worker="w1", output={}),
        lambda: env.svc.fail(
            OWNER, task.id, attempt=1, worker="w1", error_code="x", error_message="m"
        ),
        lambda: env.svc.start_step(OWNER, task.id, step.id, attempt=1, worker="w1"),
    )
    for call in stale_calls:
        with pytest.raises(ConflictError):
            call()
    with pytest.raises(ConflictError):  # right attempt, wrong worker
        env.svc.start_step(OWNER, task.id, step.id, attempt=2, worker="w1")
    env.svc.start_step(OWNER, task.id, step.id, attempt=2, worker="w2")
    env.svc.complete_step(OWNER, task.id, step.id, attempt=2, worker="w2", output={})
    env.svc.complete(OWNER, task.id, attempt=2, worker="w2", output={"v": 1})
    with pytest.raises(ConflictError):  # the same completion twice
        env.svc.complete(OWNER, task.id, attempt=2, worker="w2", output={"v": 2})
    assert env.svc.get(OWNER, task.id).output == {"v": 1}


def test_the_attempt_number_fences_even_when_the_same_worker_name_claims_again(env: Env) -> None:
    task = env.task(agent_id=env.agent())
    env.svc.claim(OWNER, "w1", lease_seconds=10)
    env.clock.advance(seconds=11)
    again = env.svc.claim(OWNER, "w1")  # the restarted worker reuses its name
    assert again is not None and again.attempts == 2
    with pytest.raises(ConflictError):  # the first run, still alive somewhere, is refused
        env.svc.complete(OWNER, task.id, attempt=1, worker="w1", output={})
    assert env.svc.complete(OWNER, task.id, attempt=2, worker="w1", output={}).output == {}


def test_a_lapsed_claim_with_no_attempts_left_fails_the_task(env: Env) -> None:
    task = env.task(agent_id=env.agent(), max_attempts=1)
    env.svc.claim(OWNER, "w1", lease_seconds=10)
    env.clock.advance(seconds=11)
    assert env.svc.claim(OWNER, "w2") is None
    failed = env.svc.get(OWNER, task.id)
    assert (failed.status, failed.error_code) == (TaskStatus.FAILED, "lease_expired")
    assert env.events(task.id)[-1] == "task.failed"


def test_claiming_prefers_priority_then_age_and_one_claim_is_exclusive(env: Env) -> None:
    agent = env.agent()
    low = env.task(agent_id=agent, priority=10)
    env.clock.advance(seconds=1)
    older = env.task(agent_id=agent, priority=60)
    env.clock.advance(seconds=1)
    newer = env.task(agent_id=agent, priority=60)
    order = [env.svc.claim(OWNER, f"w{i}") for i in range(4)]
    assert [t.id for t in order if t] == [older.id, newer.id, low.id]
    assert order[3] is None
    with pytest.raises(ValueError, match="worker"):
        env.svc.claim(OWNER, "", 10)
    with pytest.raises(ValueError, match="lease"):
        env.svc.claim(OWNER, "w", 0)


def test_concurrent_workers_never_claim_the_same_task(env: Env) -> None:
    agent = env.agent()
    ids = {env.task(agent_id=agent).id for _ in range(40)}
    claimed: list[UUID] = []
    guard = threading.Lock()
    barrier = threading.Barrier(8)

    def worker(name: str) -> None:
        barrier.wait()
        while (task := env.svc.claim(OWNER, name)) is not None:
            with guard:
                claimed.append(task.id)

    threads = [threading.Thread(target=worker, args=(f"w{i}",)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(claimed, key=str) == sorted(ids, key=str)  # each exactly once, none lost
    assert all(env.svc.get(OWNER, i).attempts == 1 for i in ids)


def test_only_one_of_many_racing_workers_wins_a_single_task(env: Env) -> None:
    env.task(agent_id=env.agent())
    results: list[Any] = []
    barrier = threading.Barrier(16)

    def worker(name: str) -> None:
        barrier.wait()
        results.append(env.svc.claim(OWNER, name))

    threads = [threading.Thread(target=worker, args=(f"w{i}",)) for i in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len([r for r in results if r is not None]) == 1


# ---------------------------------------------------------------------------- idempotency


def test_the_same_idempotency_key_and_body_returns_the_same_task_once(env: Env) -> None:
    body = {"title": "Send invoice", "input": {"n": 7}, "idempotency_key": "order-7"}
    first = env.send("POST", TENANT_A, "/tasks", "owner_a", body)
    again = env.send("POST", TENANT_A, "/tasks", "member_a", body)  # a retry, even by a colleague
    assert first.status_code == again.status_code == 201
    assert first.json()["id"] == again.json()["id"]
    assert len(env.svc.list_tasks(OWNER)) == 1
    assert env.events(UUID(first.json()["id"])) == ["task.created"]  # no second history


def test_a_reused_key_with_a_different_body_is_a_conflict(env: Env) -> None:
    env.task(idempotency_key="k1", input={"a": 1})
    variants: list[dict[str, Any]] = [
        {"input": {"a": 2}},
        {"input": {"a": 1}, "priority": 51},
        {"input": {"a": 1}, "agent_id": env.agent()},
    ]
    for fields in variants:
        with pytest.raises(ConflictError):
            env.task(idempotency_key="k1", **fields)
    assert len(env.svc.list_tasks(OWNER)) == 1


def test_idempotency_keys_are_per_tenant(env: Env) -> None:
    a = env.task(idempotency_key="shared")
    b = env.task(OWNER_B, idempotency_key="shared")
    assert a.id != b.id and a.tenant_id != b.tenant_id


def test_a_request_that_loses_the_insert_race_returns_the_winner(env: Env) -> None:
    winner = env.task(idempotency_key="race")

    class Racing(InMemoryRepository):
        calls = 0

        def find_by_key(self, who: TenantPrincipal, key: str) -> Any:
            Racing.calls += 1
            return None if Racing.calls == 1 else env.repo.find_by_key(who, key)

        def insert_task(self, who: TenantPrincipal, task: NewTask, steps: Any) -> Any:
            return env.repo.insert_task(who, task, steps)  # the unique index says no

    svc = TaskService(Racing(env.clock.now), env.agents, env.skills, env.memory)
    again = svc.create(OWNER, TaskCreate(title="job", idempotency_key="race"))
    assert again.id == winner.id and len(env.svc.list_tasks(OWNER)) == 1


# ---------------------------------------------------------------------------- cancellation


@pytest.mark.parametrize("stage", ["pending", "queued", "running", "retrying"])
def test_a_task_can_be_cancelled_from_every_non_terminal_state(env: Env, stage: str) -> None:
    task = env.task(agent_id=env.agent() if stage != "pending" else None)
    if stage in ("running", "retrying"):
        env.svc.claim(OWNER, "w1")
    if stage == "retrying":
        env.svc.fail(OWNER, task.id, attempt=1, worker="w1", error_code="x", error_message="m")
    cancelled = env.svc.cancel(OWNER, task.id, TaskCancel(reason="no longer needed"))
    assert cancelled.status is TaskStatus.CANCELLED and cancelled.completed_at is not None
    assert cancelled.claimed_by is None
    last = env.svc.events(OWNER, task.id)[-1]
    assert (last.type, last.data) == (EventType.CANCELLED, {"reason": "no longer needed"})
    assert env.svc.claim(OWNER, "w2") is None


def test_a_cancelled_running_task_rejects_its_workers_late_result(env: Env) -> None:
    task = env.task(agent_id=env.agent(), steps=[{"title": "s"}])
    env.svc.claim(OWNER, "w1")
    step = env.svc.steps(OWNER, task.id)[0]
    env.svc.start_step(OWNER, task.id, step.id, attempt=1, worker="w1")
    env.svc.cancel(OWNER, task.id, TaskCancel())
    with pytest.raises(ConflictError):
        env.svc.complete_step(OWNER, task.id, step.id, attempt=1, worker="w1", output={})
    with pytest.raises(ConflictError):
        env.svc.complete(OWNER, task.id, attempt=1, worker="w1", output={})
    assert env.svc.get(OWNER, task.id).status is TaskStatus.CANCELLED


def test_cancel_over_http_takes_an_optional_reason(env: Env) -> None:
    one, two = env.task(), env.task()
    assert env.send("POST", TENANT_A, f"/tasks/{one.id}/cancel", "owner_a").status_code == 200
    reasoned = env.send("POST", TENANT_A, f"/tasks/{two.id}/cancel", "owner_a", {"reason": "dup"})
    assert reasoned.json()["status"] == "cancelled"
    bad = env.send("POST", TENANT_A, f"/tasks/{env.task().id}/cancel", "owner_a", {"x": 1})
    assert bad.status_code == 422


# ---------------------------------------------------------------------------- events


def test_events_are_persisted_ordered_tenant_scoped_and_pageable(env: Env) -> None:
    task = env.task(agent_id=env.agent(), steps=[{"title": "s"}])
    run_to_completion(env, task.id)
    events = env.svc.events(OWNER, task.id)
    assert [e.type.value for e in events] == [
        "task.created",
        "task.assigned",
        "task.queued",
        "task.started",
        "step.started",
        "step.completed",
        "task.completed",
    ]
    assert all(a.seq < b.seq for a, b in pairwise(events))
    assert all(e.actor_id == USER_ID and e.tenant_id == TENANT_A for e in events)
    page = env.svc.events(OWNER, task.id, after_seq=events[2].seq, limit=2)
    assert [e.seq for e in page] == [events[3].seq, events[4].seq]
    over_http = env.send("GET", TENANT_A, f"/tasks/{task.id}/events?after_seq=0&limit=3", "owner_a")
    assert over_http.status_code == 200 and len(over_http.json()) == 3
    assert "tenant_id" not in over_http.json()[0] and "actor_id" not in over_http.json()[0]
    other = env.task(OWNER_B)
    assert env.svc.events(OWNER_B, other.id)[0].tenant_id == TENANT_B


def test_events_carry_ids_and_statuses_never_copies_of_payloads(env: Env) -> None:
    task = env.task(agent_id=env.agent(), input={"secret": "do-not-copy"})
    run_to_completion(env, task.id)
    assert "do-not-copy" not in " ".join(str(e.data) for e in env.svc.events(OWNER, task.id))


# ---------------------------------------------------------------------------- memory and skills


def skill_body(name: str) -> SkillCreate:
    return SkillCreate(
        name=name,
        instructions="Summarize the text.",
        required_tools=[],
        input_schema=CONTRACT,
        output_schema=CONTRACT,
    )


def test_a_task_pins_a_skill_version_its_agent_holds(env: Env) -> None:
    agent, other = env.agent(), env.agent()
    skill = env.skills.create_skill(OWNER, skill_body("S"))
    env.skills.assign(OWNER, agent, skill.id, 1)
    pinned = env.task(agent_id=agent, skill_id=skill.id, skill_version=1)
    assert (pinned.skill_id, pinned.skill_version) == (skill.id, 1)
    with pytest.raises(ConflictError):  # this agent does not hold the skill
        env.task(agent_id=other, skill_id=skill.id, skill_version=1)
    with pytest.raises(ConflictError):  # nor may the task be moved to it
        env.svc.assign(OWNER, pinned.id, TaskAssign(agent_id=other))
    with pytest.raises(TenantNotFoundError):
        env.task(skill_id=skill.id, skill_version=9)
    with pytest.raises(TenantNotFoundError):
        env.task(skill_id=uuid4(), skill_version=1)
    env.skills.update_skill(OWNER, skill.id, SkillUpdate(enabled=False))
    with pytest.raises(ConflictError):  # a disabled skill takes no new tasks
        env.task(agent_id=agent, skill_id=skill.id, skill_version=1)


def test_a_skill_and_its_version_go_together(env: Env) -> None:
    for fields in ({"skill_id": str(uuid4())}, {"skill_version": 1}):
        response = env.send("POST", TENANT_A, "/tasks", "owner_a", {"title": "t", **fields})
        assert response.status_code == 422


def test_resolving_a_task_reads_the_pinned_skill_and_memory_instead_of_copies(env: Env) -> None:
    agent = env.agent()
    skill = env.skills.create_skill(OWNER, skill_body("S"))
    env.skills.assign(OWNER, agent, skill.id, 1)
    env.skills.publish_version(
        OWNER,
        skill.id,
        SkillVersionCreate(
            instructions="NEW instructions",
            required_tools=[],
            input_schema=CONTRACT,
            output_schema=CONTRACT,
        ),
    )
    env.memory.create_memory(
        OWNER,
        MemoryCreate(
            category="business", fact_key="hours", content="Open 9 to 5", source_kind="user_stated"
        ),
    )
    env.memory.create_memory(
        OWNER,
        MemoryCreate(
            category="customer",
            subject_ref="cust-1",
            fact_key="pref",
            content="Prefers email",
            source_kind="user_stated",
        ),
    )
    env.memory.create_memory(
        OWNER,
        MemoryCreate(
            category="customer",
            subject_ref="cust-2",
            fact_key="pref",
            content="Prefers phone",
            source_kind="user_stated",
        ),
    )
    conversation = env.memory.create_conversation(OWNER, ConversationCreate(subject_ref="cust-1"))
    env.memory.add_message(
        OWNER, conversation.id, MessageCreate(role="customer", content="Where is my order?")
    )
    task = env.task(
        agent_id=agent,
        skill_id=skill.id,
        skill_version=1,
        subject_ref="cust-1",
        conversation_id=conversation.id,
    )
    assert "instructions" not in task.model_dump()  # a reference, not a copy
    resolved = env.svc.resolve(OWNER, task.id)
    assert resolved.skill is not None and resolved.skill.version == 1
    assert resolved.skill.instructions == "Summarize the text."  # the pinned v1, not the newer v2
    assert resolved.memory is not None
    assert [m.content for m in resolved.memory.business_memories] == ["Open 9 to 5"]
    assert [m.content for m in resolved.memory.customer_memories] == ["Prefers email"]
    assert [m.content for m in resolved.memory.recent_messages] == ["Where is my order?"]
    dumped = resolved.model_dump_json()
    assert "Prefers phone" not in dumped and "tenant_id" not in dumped
    over_http = env.send("GET", TENANT_A, f"/tasks/{task.id}/context", "member_a")
    assert over_http.status_code == 200 and over_http.json()["skill"]["version"] == 1


def test_a_task_without_references_resolves_with_business_context_only(env: Env) -> None:
    resolved = env.svc.resolve(OWNER, env.task().id)
    assert resolved.skill is None and resolved.memory is not None
    assert resolved.memory.customer_memories == [] and resolved.memory.recent_messages == []


# ---------------------------------------------------------------------------- authorization

ROUTES = [
    ("POST", "/tasks", {"title": "t"}),
    ("GET", "/tasks", None),
    ("GET", "/tasks/{id}", None),
    ("POST", "/tasks/{id}/assign", {"agent_id": "{agent}"}),
    ("POST", "/tasks/{id}/cancel", None),
    ("POST", "/tasks/{id}/delegate", {"title": "t", "agent_id": "{agent}"}),
    ("GET", "/tasks/{id}/steps", None),
    ("GET", "/tasks/{id}/progress", None),
    ("GET", "/tasks/{id}/result", None),
    ("GET", "/tasks/{id}/events", None),
    ("GET", "/tasks/{id}/context", None),
]


def fill(path: str, body: object, task_id: UUID, agent: UUID) -> tuple[str, object]:
    filled = path.replace("{id}", str(task_id))
    if isinstance(body, dict):
        body = {k: str(agent) if v == "{agent}" else v for k, v in body.items()}
    return filled, body


@pytest.mark.parametrize(("method", "path", "body"), ROUTES)
def test_owners_and_members_are_allowed_and_viewers_get_403_everywhere(
    env: Env, method: str, path: str, body: object
) -> None:
    agent = env.agent()
    task = env.task(agent_id=agent)
    running = env.svc.claim(OWNER, "w1")  # a live parent so delegation is possible
    assert running is not None
    target = env.agent()
    url, payload = fill(path, body, task.id, target)
    assert env.send(method, TENANT_A, url, "viewer_a", payload).status_code == 403
    assert env.send(method, TENANT_A, url, None, payload).status_code == 401
    assert env.send(method, TENANT_A, url, "inactive", payload).status_code in (401, 403)
    for user in ("member_a", "owner_a"):
        status = env.send(method, TENANT_A, url, user, payload).status_code
        assert status in (200, 201, 409), (user, status)


def test_a_viewer_changes_nothing_even_by_service_call(env: Env) -> None:
    task = env.task(agent_id=env.agent())
    calls = (
        lambda: env.svc.create(VIEWER, TaskCreate(title="t")),
        lambda: env.svc.get(VIEWER, task.id),
        lambda: env.svc.list_tasks(VIEWER),
        lambda: env.svc.cancel(VIEWER, task.id, TaskCancel()),
        lambda: env.svc.claim(VIEWER, "w1"),
        lambda: env.svc.complete(VIEWER, task.id, attempt=1, worker="w", output={}),
        lambda: env.svc.resolve(VIEWER, task.id),
    )
    for call in calls:
        with pytest.raises(PermissionDeniedError):
            call()
    assert env.svc.get(OWNER, task.id).status is TaskStatus.QUEUED


def test_without_a_task_repository_the_routes_answer_503() -> None:
    w = build_world()
    headers = {"Authorization": f"Bearer {w.tokens['owner_a']}"}
    response = w.client.get(f"/api/v1/client/tenants/{TENANT_A}/tasks", headers=headers)
    assert response.status_code == 503 and response.json() == {"detail": "Service unavailable"}


def test_history_search_finds_words_late_in_a_chat_request_but_no_internal_prompt(
    env: Env,
) -> None:
    words = "Plan the launch. " * 40 + "and book the LATE-WORD venue"
    step = {"title": "reply", "input": {"model": {"model": "m", "prompt": words}}}
    chat = env.svc.create(
        OWNER, TaskCreate(title="Reply: Plan", idempotency_key="turn:1", steps=[step])
    )
    env.svc.create(OWNER, TaskCreate(title="Other", steps=[step]))  # not a chat request

    def found(who: TenantPrincipal, text: str) -> list[UUID]:
        rows = env.svc.list_tasks(
            who, status=None, agent_id=None, parent_task_id=None, limit=50, search=text
        )
        return [t.id for t in rows]

    assert found(OWNER, "late-word VENUE") == [chat.id]
    assert found(OWNER_B, "late-word") == []
