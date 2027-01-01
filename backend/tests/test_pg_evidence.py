# ruff: noqa: F811
"""``ev2_0001`` on a real PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): kept pictures
belong to one client, to its owners and members, and to fourteen days (S7-T05)."""

from typing import Any
from uuid import UUID, uuid4

import pytest

import app.tasks.evidence_postgres as store
from app.tasks.evidence import MAX_PICTURE_BYTES
from app.tasks.evidence_postgres import PostgresEvidence
from app.tasks.evidence_sql import downgrade_statements, upgrade_statements
from app.tasks.models import EventType
from app.tasks.postgres import PostgresTaskRepository
from tests.pg_support import Cluster, principal_of
from tests.test_pg_integration import (  # noqa: F401
    DbError,
    Stack,
    fresh_cluster,
    pg_cluster,
    stack,
)
from tests.test_pg_service_paths import _runtime

pytestmark = pytest.mark.pgreal
ALL = "SELECT id FROM nexoro.task_pictures"
INSERT = (
    "INSERT INTO nexoro.task_pictures (id, tenant_id, task_id, number, moment, width, height, "
    "size_bytes, image) VALUES (%s, %s, %s, %s, 'seen', 1, 1, %s, %s)"
)


class Work:
    """A task a worker holds, and the pictures of it."""

    def __init__(self, stack: Stack, who: Any = None) -> None:
        self.stack, self.who = stack, who or stack.member()
        self.p = principal_of(self.who)
        self.kept = PostgresEvidence(stack.engine, stack.signer)
        queued = stack.task(self.who, stack.agent(self.who))
        claimed = stack.claim(self.who, "w1")
        assert claimed is not None and claimed.id == queued.id
        self.task, self.id = claimed, claimed.id

    def see(self, png: bytes = b"png", worker: str = "w1") -> bool:
        return self.kept.see(self.p, self.task, worker, png, (640, 480))

    def act(self, **did: object) -> bool:
        return self.kept.act(self.p, self.task, "w1", **(did or {"do": "click", "x": 1, "y": 2}))

    def both(self, png: bytes = b"png") -> None:
        assert self.act() and self.see(png)

    def moments(self) -> list[tuple[int, str]]:
        return [(x.number, x.moment) for x in self.kept.pictures(self.p, self.id)]

    def events(self, kind: EventType) -> list[tuple[UUID | None, dict[str, Any]]]:
        repo = PostgresTaskRepository(self.stack.engine, self.stack.signer)
        found = repo.list_events(self.p, self.id, after_seq=0, limit=200)
        return [(e.actor_id, e.data) for e in found if e.type is kind]


def age(stack: Stack, work: Work, span: str) -> None:
    with stack.cluster.admin() as c:
        c.execute(
            "UPDATE nexoro.task_pictures SET taken_at = now() - %s::interval WHERE tenant_id = %s",
            (span, work.who.tenant),
        )


def rows(stack: Stack, work: Work) -> int:
    """What is really stored, whoever may see it."""
    with stack.cluster.admin() as c:
        sql = "SELECT count(*) FROM nexoro.task_pictures WHERE tenant_id = %s"
        found = c.execute(sql, (work.who.tenant,)).fetchone()
    assert found is not None
    return int(found[0])


def test_the_key_moments_of_a_task_are_kept(stack: Stack) -> None:
    work = Work(stack)
    assert work.see(b"first") and work.see(b"second")
    assert work.moments() == [(1, "seen")]  # a newer look replaces a mere look
    assert work.kept.asked(work.p, work.task, "w1") and work.kept.asked(work.p, work.task, "w1")
    work.both(b"third")
    assert work.see(b"last")
    assert work.moments() == [(1, "asked"), (2, "after"), (3, "seen")]
    found = work.kept.pictures(work.p, work.id)
    images = [work.kept.image(work.p, work.id, x.id) for x in found]
    assert images == [b"second", b"third", b"last"]
    assert work.kept.image(work.p, uuid4(), found[0].id) is None  # not that task's
    assert work.events(EventType.AGENT_ACTION) == [
        (work.who.user, {"do": "click", "x": "1", "y": "2"})
    ]


def test_a_worker_that_lost_the_task_keeps_nothing(stack: Stack) -> None:
    work = Work(stack)
    assert not work.see(worker="w2")
    stale = work.task.model_copy(update={"attempts": 7})
    assert not work.kept.act(work.p, stale, "w1", do="click")
    assert not work.kept.asked(work.p, stale, "w1")
    assert work.moments() == [] and work.events(EventType.AGENT_ACTION) == []


def test_the_limits(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    work = Work(stack)
    for _ in range(25):
        work.both()
    assert [n for n, _ in work.moments()] == [*range(1, 11), *range(16, 26)]
    other = Work(stack)
    other.both()
    monkeypatch.setattr(store, "MAX_CLIENT_BYTES", 35)
    second = Work(stack, work.who)  # the limit counts all tasks of the client
    second.both(b"x" * 30)
    assert work.moments() == [(25, "after")] and second.moments() == [(1, "after")]
    assert rows(stack, other) == 1  # another client's room is its own
    with pytest.raises(DbError) as big:
        png = b"x" * (MAX_PICTURE_BYTES + 1)
        args = (uuid4(), work.who.tenant, work.id, 99, len(png), png)
        stack.sql(work.who, INSERT, args)
    assert big.value.code == "23514"


def test_clients_and_roles_are_separated_by_the_database(stack: Stack) -> None:
    work, other = Work(stack), stack.member()
    work.both()
    [picture] = work.kept.pictures(work.p, work.id)
    member = stack.member(work.who.tenant, "member")
    viewer = stack.member(work.who.tenant, "viewer")
    assert work.kept.image(principal_of(member), work.id, picture.id) == b"png"
    for who in (viewer, other):
        p = principal_of(who)
        assert stack.read(who, ALL) == [] and work.kept.pictures(p, work.id) == []
        assert work.kept.image(p, work.id, picture.id) is None
        assert work.kept.delete(p, work.id) == 0
        assert stack.sql(who, "UPDATE nexoro.task_pictures SET moment = 'asked'") == 0
        with pytest.raises(DbError) as refused:
            stack.sql(who, INSERT, (uuid4(), work.who.tenant, work.id, 9, 1, b"x"))
        assert refused.value.code == "42501"
    with pytest.raises(DbError) as refused:  # not onto another client's task either
        stack.sql(other, INSERT, (uuid4(), other.tenant, work.id, 9, 1, b"x"))
    assert refused.value.code == "23503"
    with pytest.raises(DbError) as refused:  # nobody makes a picture younger
        stack.sql(work.who, "UPDATE nexoro.task_pictures SET taken_at = now()")
    assert refused.value.code == "42501"
    assert rows(stack, work) == 1


def test_an_owner_deletes_them_early_and_the_history_says_so(stack: Stack) -> None:
    work = Work(stack)
    work.both()
    work.both()
    assert work.kept.delete(work.p, work.id) == 2 and work.kept.delete(work.p, work.id) == 0
    assert rows(stack, work) == 0
    assert work.events(EventType.PICTURES_DELETED) == [(work.who.user, {"count": "2"})]


def test_after_fourteen_days_they_are_hidden_and_then_deleted(stack: Stack) -> None:
    old, suspended, young = Work(stack), Work(stack), Work(stack)
    for work in (old, suspended, young):
        work.both()
    age(stack, young, "13 days 23 hours")
    for work in (old, suspended):
        age(stack, work, "14 days 1 second")
    with stack.cluster.admin() as c:
        c.execute(
            "UPDATE nexoro.tenants SET status = 'suspended' WHERE id = %s",
            (suspended.who.tenant,),
        )
    assert old.moments() == [] and rows(stack, old) == 1  # hidden before the clean-up has run
    assert old.kept.purge() >= 2 and old.kept.purge() == 0
    assert [rows(stack, w) for w in (old, suspended, young)] == [0, 0, 1]
    assert old.events(EventType.AGENT_ACTION) != []  # what it did stays


@pytest.mark.parametrize("switch", ["on", "off"])
def test_the_real_worker_keeps_by_switch_and_always_cleans_up(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, switch: str
) -> None:
    old = Work(stack)
    old.both()
    age(stack, old, "15 days")
    runtime = _runtime(stack, monkeypatch, NEXORO_TASK_EVIDENCE=switch)
    try:
        runner: Any = runtime.dispatcher._runner
        assert isinstance(runner._evidence, PostgresEvidence) == (switch == "on")
        assert runtime.watch is not None and runtime.watch() == 0
        assert rows(stack, old) == 0
    finally:
        runtime.close()


def test_the_rollback_refuses_while_there_is_evidence(fresh_cluster: Cluster) -> None:
    cluster = fresh_cluster
    cluster.migrate()
    cluster.add_signing_key()

    def run(statements: list[Any]) -> None:
        with cluster.admin() as conn, conn.transaction():
            for statement in statements:
                conn.execute(statement.sql)

    run(downgrade_statements())
    run(upgrade_statements())
    work = Work(Stack(cluster))
    work.both()
    with pytest.raises(Exception, match="ev2 rollback refused"):
        run(downgrade_statements())
    assert work.moments() == [(1, "after")]  # the whole attempt was undone
