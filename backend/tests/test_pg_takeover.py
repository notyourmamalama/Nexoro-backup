# ruff: noqa: F811
"""``tk1_0001`` on a real PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): a paused task, one
person at a time at its computer, and the history that says who did what (S7-T06, T07, T09)."""

from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import UUID

import pytest

from app.execution.runner import TaskRunner
from app.skills.errors import ConflictError
from app.tasks.models import EventType, Task, TaskStatus
from app.tasks.pause_sql import downgrade_statements, upgrade_statements
from app.tasks.postgres import PostgresTaskRepository
from tests.pg_support import Cluster, principal_of
from tests.test_pg_agent_stop import Staff
from tests.test_pg_integration import (  # noqa: F401
    DbError,
    Stack,
    fresh_cluster,
    pg_cluster,
    stack,
)

pytestmark = pytest.mark.pgreal


class Paused:
    """A claimed task that ``who`` has asked to pause."""

    def __init__(self, stack: Stack, seconds: int = 900) -> None:
        self.stack, self.who = stack, stack.member()
        self.agent = stack.agent(self.who)
        self.repo = PostgresTaskRepository(stack.engine, stack.signer)
        self.p = principal_of(self.who)
        self.id = stack.task(self.who, self.agent).id
        self.claimed = self.claim()
        assert self.pause(seconds)

    def claim(self) -> Task:
        found = self.stack.claim(self.who, "w1")
        assert found is not None and found.id == self.id
        return found

    def pause(self, seconds: int = 900) -> bool:
        return self.repo.pause_for_person(
            self.p, self.id, attempt=self.claimed.attempts, worker="w1", by=self.who.user,
            seconds=seconds,
        )  # fmt: skip

    def as_user(self, who: Any) -> Any:
        return principal_of(who)

    def task(self) -> Task:
        found = self.repo.get_task(self.p, self.id)
        assert found is not None
        return found

    def history(self) -> list[tuple[EventType, UUID | None]]:
        events = self.repo.list_events(self.p, self.id, after_seq=0, limit=200)
        kinds = ("task.paused", "task.resumed", "control.")
        return [(e.type, e.actor_id) for e in events if e.type.value.startswith(kinds)]


def test_pause_take_act_return_and_go_on(stack: Stack) -> None:
    job = Paused(stack)
    task = job.task()
    assert task.status is TaskStatus.PAUSED and task.available_at is not None
    assert (task.claimed_by, task.attempts) == (None, 1)
    assert stack.claim(job.who, "w2") is None  # no worker can take it
    assert not job.pause()  # the claim is gone: a second pause changes nothing
    me = job.who.user
    assert not job.repo.record_control(job.p, job.id, do="click")  # not taken yet
    assert job.repo.take_control(job.p, job.id) and job.repo.take_control(job.p, job.id)
    assert job.repo.controller(job.p, job.id) == me
    assert job.repo.record_control(job.p, job.id, do="type", characters=5)
    other = job.as_user(stack.member(job.who.tenant))
    assert not job.repo.take_control(other, job.id)
    assert not job.repo.record_control(other, job.id, do="click")
    assert job.repo.resume_paused(other, job.id) is None
    queued = job.repo.resume_paused(job.p, job.id)
    assert queued is not None and queued.status is TaskStatus.QUEUED
    assert queued.max_attempts == task.max_attempts + 1 and queued.available_at is None
    assert job.repo.controller(job.p, job.id) is None
    assert job.claim().attempts == 2 and job.repo.was_resumed(job.p, job.id)
    assert job.history() == [
        (EventType.PAUSED, me),
        (EventType.CONTROL_TAKEN, me),
        (EventType.CONTROL_ACTION, me),
        (EventType.CONTROL_RETURNED, me),
        (EventType.RESUMED, me),
    ]


def test_only_a_resumed_attempt_needs_the_kept_machine(stack: Stack) -> None:
    who = stack.member()
    repo, p = PostgresTaskRepository(stack.engine, stack.signer), principal_of(who)
    task = stack.task(who, stack.agent(who))
    assert not repo.was_resumed(p, task.id)
    assert stack.claim(who, "w1") is not None and not repo.was_resumed(p, task.id)


def test_two_owners_at_the_same_moment_and_only_one_gets_it(stack: Stack) -> None:
    job = Paused(stack)
    people = [job.p] + [job.as_user(stack.member(job.who.tenant)) for _ in range(5)]
    with ThreadPoolExecutor(6) as pool:
        got = list(pool.map(lambda p: job.repo.take_control(p, job.id), people))
    assert sum(got) == 1
    assert job.repo.controller(job.p, job.id) == people[got.index(True)].user_id
    assert [kind for kind, _ in job.history()].count(EventType.CONTROL_TAKEN) == 1


def test_nobody_resumes_in_time(stack: Stack) -> None:
    job = Paused(stack, seconds=0)
    assert not job.repo.take_control(job.p, job.id)
    assert job.repo.resume_paused(job.p, job.id) is None
    [ended] = job.repo.expire_approvals(job.p)
    assert (ended.id, ended.status, ended.error_code) == (
        job.id, TaskStatus.FAILED, "pause_expired",
    )  # fmt: skip
    assert job.repo.expire_approvals(job.p) == []


def test_another_client_sees_and_changes_nothing(stack: Stack) -> None:
    job = Paused(stack)
    stranger = principal_of(stack.member())
    assert not job.repo.take_control(stranger, job.id)
    assert not job.repo.record_control(stranger, job.id, do="click")
    assert job.repo.resume_paused(stranger, job.id) is None
    assert job.repo.controller(stranger, job.id) is None
    assert job.repo.expire_approvals(stranger) == []
    assert job.task().status is TaskStatus.PAUSED


def test_a_staff_stop_binds_the_person_in_control(stack: Stack) -> None:
    """S7-T08: no action, no hand-back, and the worker's watcher is told to delete the machine."""
    job, tasks = Paused(stack), stack.tasks
    other = Paused(stack)
    tasks.take_control(job.p, job.id)
    tasks.take_control(other.p, other.id)
    assert Staff(stack.cluster).stop(job.who.tenant, job.agent, True, "checking") == "ok"
    before = job.history()
    for attempt in (tasks.take_control, tasks.record_control, tasks.resume):
        with pytest.raises(ConflictError):
            attempt(job.p, job.id)
    assert job.history() == before and job.task().status is TaskStatus.PAUSED
    told: list[bool] = []

    def look(stopped: Any) -> int:
        told.extend((stopped(job.p, job.id), stopped(other.p, other.id)))
        return 0

    runner = TaskRunner(tasks, stack.executor, stack.sandbox)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(stack.sandbox, "end_due", look)
        runner.end_due()
        with stack.cluster.admin() as conn:  # the other client is suspended: its context is refused
            conn.execute(
                "UPDATE nexoro.tenants SET status = 'suspended' WHERE id = %s", [other.who.tenant]
            )
        runner.end_due()
    assert told == [True, False, True, True]


def test_the_history_cannot_be_changed(stack: Stack) -> None:
    job = Paused(stack)
    assert job.repo.take_control(job.p, job.id)
    for statement in (
        "UPDATE nexoro.task_events SET type = 'control.returned'",
        "DELETE FROM nexoro.task_events",
    ):
        with pytest.raises(DbError):
            stack.sql(job.who, statement)


def test_the_rollback_refuses_while_there_is_history_and_restores_the_rules(
    fresh_cluster: Cluster,
) -> None:
    cluster = fresh_cluster
    cluster.migrate()
    cluster.add_signing_key()

    def run(statements: list[Any]) -> None:
        with cluster.admin() as conn, conn.transaction():
            for statement in statements:
                conn.execute(statement.sql)

    def rule(name: str) -> str:
        query = "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = %s"
        with cluster.admin() as conn:
            row = conn.execute(query, [name]).fetchone()
        assert row is not None
        return str(row[0])

    run(downgrade_statements())
    assert "paused" not in rule("tasks_status_check") + rule("tasks_agent_rule")
    assert "control" not in rule("task_events_type_check")
    run(upgrade_statements())
    job = Paused(Stack(cluster))
    with pytest.raises(Exception, match="tk1 rollback refused"):
        run(downgrade_statements())
    assert job.task().status is TaskStatus.PAUSED  # the whole attempt was undone
    assert "paused" in rule("tasks_status_check")
