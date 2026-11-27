# ruff: noqa: E501, F811
"""Queue-side failure of a conversation turn on a REAL PostgreSQL 17: a lease that lapses with no
attempts left leaves exactly one ``turn.failed``, written by the next claim (any worker)."""

from typing import Any
from uuid import UUID

import pytest

from app.core.security.contracts import TenantPrincipal
from app.memory.models import ConversationCreate, TurnCreate
from app.memory.repository import StaleClaimError
from app.memory.turns import TurnService
from app.skills.errors import ConflictError
from app.tasks.models import Task, TaskStatus
from app.tasks.service import TaskService
from tests.pg_support import Cluster, Member, principal_of, rows
from tests.test_pg_integration import (  # noqa: F401 - fixtures are imported so pytest finds them here
    Stack,
    fresh_cluster,
    lapse,
    pg_cluster,
    stack,
)

pytestmark = pytest.mark.pgreal

ALIASES = {"nano": "nano", "worker": "worker", "boss": "boss"}


class Rig:
    def __init__(self, stack: Stack) -> None:
        self.stack = stack
        holder: dict[str, TurnService] = {}
        self.tasks = TaskService(
            stack.tasks_repo,
            stack.agents,
            stack.skills,
            stack.memory,
            on_failed=lambda p, t, c: holder["t"].record_failure(p, t, c),
        )
        self.turns = holder["t"] = TurnService(stack.memory, self.tasks)

    def turn(self, who: Member) -> tuple[UUID, UUID, TenantPrincipal]:
        me = principal_of(who)
        agent = self.stack.agent(who)
        cid = self.stack.memory.create_conversation(
            me, ConversationCreate(agent_id=agent, subject_ref="cust-1")
        ).id
        out = self.turns.send_turn(me, cid, TurnCreate(content="q"), ALIASES)
        assert out.task_id is not None
        return cid, out.task_id, me

    def claim(self, me: TenantPrincipal, worker: str, lease: int = 60) -> Task | None:
        return self.tasks.claim(me, worker, lease)

    def exhaust(self, who: Member, me: TenantPrincipal, task_id: UUID) -> Task:
        """Hold and lapse all 3 attempts; the last lapsed claim is returned, not yet settled."""
        last: Task | None = None
        for i in range(3):
            last = self.claim(me, f"w{i + 1}")
            assert last is not None and last.id == task_id
            lapse(self.stack, who, last)
        assert last is not None
        return last


def failed(cluster: Cluster, cid: UUID) -> list[tuple[Any, ...]]:
    return rows(
        cluster,
        "SELECT task_id, data FROM nexoro.conversation_events WHERE conversation_id = %s AND type = 'turn.failed'",
        [cid],
    )


def status(cluster: Cluster, task_id: UUID) -> tuple[Any, ...]:
    return rows(cluster, "SELECT status, error_code FROM nexoro.tasks WHERE id = %s", [task_id])[0]


def test_an_exhausted_lease_gives_exactly_one_turn_failed_after_the_next_claim(
    stack: Stack,
) -> None:
    a = stack.member()
    r = Rig(stack)
    cid, tid, me = r.turn(a)
    r.exhaust(a, me, tid)
    assert failed(stack.cluster, cid) == []
    assert r.claim(me, "other") is None
    assert status(stack.cluster, tid) == ("failed", "lease_expired")
    assert failed(stack.cluster, cid) == [(tid, {"code": "lease_expired"})]


def test_a_task_with_attempts_left_gets_no_turn_failed(stack: Stack) -> None:
    a = stack.member()
    r = Rig(stack)
    cid, tid, me = r.turn(a)
    first = r.claim(me, "w1")
    assert first is not None
    lapse(stack, a, first)
    second = r.claim(me, "w2")
    assert second is not None and second.id == tid and second.attempts == 2
    assert failed(stack.cluster, cid) == []


def test_repeated_passes_never_add_a_second_turn_failed(stack: Stack) -> None:
    a = stack.member()
    r = Rig(stack)
    cid, tid, me = r.turn(a)
    r.exhaust(a, me, tid)
    for i in range(3):
        assert r.claim(me, f"x{i}") is None
    assert len(failed(stack.cluster, cid)) == 1


def test_a_stale_worker_cannot_complete_reply_or_overwrite_the_failed_task(stack: Stack) -> None:
    a = stack.member()
    r = Rig(stack)
    cid, tid, me = r.turn(a)
    stale = r.exhaust(a, me, tid)
    step = r.tasks.steps(me, tid)[0]
    r.claim(me, "other")
    assert status(stack.cluster, tid) == ("failed", "lease_expired")
    with pytest.raises((ConflictError, StaleClaimError)):
        r.tasks.complete_step(
            me, tid, step.id, attempt=stale.attempts, worker="w3", output={"text": "x"}
        )
    with pytest.raises((ConflictError, StaleClaimError)):
        r.turns.record_reply(me, stale, step.id, "too late")
    with pytest.raises((ConflictError, StaleClaimError)):
        r.tasks.complete(me, tid, attempt=stale.attempts, worker="w3", output={})
    assert status(stack.cluster, tid) == ("failed", "lease_expired")
    assert rows(
        stack.cluster,
        "SELECT count(*) FROM nexoro.messages WHERE conversation_id = %s AND role = 'agent'",
        [cid],
    ) == [(0,)]
    assert rows(
        stack.cluster,
        "SELECT count(*) FROM nexoro.conversation_events WHERE conversation_id = %s AND type = 'turn.replied'",
        [cid],
    ) == [(0,)]
    assert len(failed(stack.cluster, cid)) == 1
    assert TaskStatus.FAILED.value == "failed"


def test_another_tenants_claim_neither_expires_nor_notifies_this_tenants_tasks(
    stack: Stack,
) -> None:
    a, b = stack.member(), stack.member()
    r = Rig(stack)
    cid, tid, me = r.turn(a)
    r.exhaust(a, me, tid)
    assert r.claim(principal_of(b), "wb") is None
    assert status(stack.cluster, tid)[0] == "running"  # unsettled: B cannot touch it
    assert failed(stack.cluster, cid) == []
    r.claim(me, "other")
    assert len(failed(stack.cluster, cid)) == 1
    # the event row belongs to A's tenant only
    assert rows(
        stack.cluster,
        "SELECT count(*) FROM nexoro.conversation_events WHERE type = 'turn.failed' AND task_id = %s AND tenant_id = %s",
        [tid, a.tenant],
    ) == [(1,)]
    assert r.turns.events(principal_of(b), None, 0, 100) == [] or all(
        e.task_id != tid for e in r.turns.events(principal_of(b), None, 0, 100)
    )
