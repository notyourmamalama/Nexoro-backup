# ruff: noqa: E501
"""A conversation turn whose task fails in the QUEUE (lease expired with no attempts left) must
leave exactly one ``turn.failed`` in the conversation feed, written by the next claim. Real
TaskService/TaskRunner/TurnService/MemoryService over the in-memory stores."""

from typing import Any
from uuid import UUID

import pytest

from app.execution.runner import TaskRunner
from app.memory.models import ConversationEvent, ConversationEventType, TurnOut
from app.memory.repository import StaleClaimError
from app.memory.turns import TurnService
from app.skills.errors import ConflictError
from app.tasks.models import Task, TaskStatus
from app.tasks.service import TaskService
from tests.test_connectors import OWNER, OWNER_B
from tests.test_conversation_turns import ConvWorld
from tests.test_escalation import say

T = ConversationEventType
LEASE = 60


def world(observer: Any = None, nano: list[Any] | None = None) -> ConvWorld:
    """A ConvWorld whose TaskService reports queue-side failures to the turn recorder."""
    w = ConvWorld(nano=nano or [])
    e = w.rig.env
    holder: dict[str, TurnService] = {}
    w.rig.tasks = TaskService(
        e.task_repo,
        e.agents,
        e.skills,
        w.memory,
        on_failed=observer or (lambda p, t, c: holder["turns"].record_failure(p, t, c)),
    )
    w.turns = holder["turns"] = TurnService(w.memory, w.rig.tasks)
    w.runner = TaskRunner(
        w.rig.tasks,
        w.rig.executor,
        w.rig.sandbox,
        usage=w.usage,
        model=w.gateway,
        escalation=w.policy,
        conversations=w.turns,
    )
    return w


def failed(w: ConvWorld, cid: UUID | None, who: Any = OWNER) -> list[ConversationEvent]:
    return [e for e in w.turns.events(who, cid, 0, 500) if e.type is T.TURN_FAILED]


def exhaust(w: ConvWorld, out: TurnOut) -> Task:
    """Claim until the last attempt is held, then let that lease lapse (not yet settled)."""
    last: Task | None = None
    for i in range(3):  # max_attempts is 3
        last = w.rig.tasks.claim(OWNER, f"w{i + 1}", LEASE)
        assert last is not None and last.id == out.task_id
        w.rig.env.clock.advance(seconds=LEASE + 1)
    assert last is not None
    return last


def settle(w: ConvWorld, worker: str = "other") -> Task | None:
    return w.rig.tasks.claim(OWNER, worker, LEASE)


def test_an_exhausted_lease_gives_exactly_one_turn_failed_after_the_next_claim() -> None:
    w = world()
    cid = w.conv(w.nano_agent).id
    out = w.send(cid)
    exhaust(w, out)
    assert failed(w, cid) == []  # nothing settled it yet
    assert settle(w) is None
    task = w.task_of(out)
    assert (task.status, task.error_code) == (TaskStatus.FAILED, "lease_expired")
    [ev] = failed(w, cid)
    assert ev.task_id == out.task_id and ev.data == {"code": "lease_expired"}


@pytest.mark.skip(reason="no existing helper builds a conversation task waiting on an approval")
def test_a_lapsed_approval_of_a_conversation_task_notifies_too() -> None:
    raise NotImplementedError


def test_a_task_with_attempts_left_is_requeued_and_no_turn_failed() -> None:
    w = world()
    cid = w.conv(w.nano_agent).id
    out = w.send(cid)
    assert w.rig.tasks.claim(OWNER, "w1", LEASE) is not None
    w.rig.env.clock.advance(seconds=LEASE + 1)
    assert settle(w, "w2") is not None  # re-claimed: it was RETRYING, not failed
    assert w.task_of(out).status is TaskStatus.RUNNING
    assert failed(w, cid) == []


def test_a_task_without_a_conversation_expires_as_before_and_writes_no_event() -> None:
    w = world()
    cid = w.conv(w.nano_agent).id
    plain = w.task(w.nano_agent, "nano")
    assert plain.conversation_id is None
    for i in range(3):
        assert w.rig.tasks.claim(OWNER, f"w{i}", LEASE) is not None
        w.rig.env.clock.advance(seconds=LEASE + 1)
    assert settle(w) is None
    done = w.rig.tasks.get(OWNER, plain.id)
    assert (done.status, done.error_code) == (TaskStatus.FAILED, "lease_expired")
    assert failed(w, cid) == [] and failed(w, None) == []


def test_repeated_expire_and_claim_passes_never_add_a_second_turn_failed() -> None:
    w = world()
    cid = w.conv(w.nano_agent).id
    out = w.send(cid)
    exhaust(w, out)
    for i in range(4):
        assert settle(w, f"x{i}") is None
        w.rig.env.clock.advance(seconds=LEASE + 1)
    assert len(failed(w, cid)) == 1


def test_a_stale_worker_cannot_complete_reply_or_overwrite_the_failed_task() -> None:
    w = world()
    cid = w.conv(w.nano_agent).id
    out = w.send(cid)
    stale = exhaust(w, out)  # attempt 3 by w3, lapsed
    step = w.rig.tasks.steps(OWNER, stale.id)[0]
    settle(w)
    assert w.task_of(out).status is TaskStatus.FAILED
    with pytest.raises((ConflictError, StaleClaimError)):
        w.rig.tasks.complete_step(
            OWNER, stale.id, step.id, attempt=stale.attempts, worker="w3", output={"text": "x"}
        )
    with pytest.raises((ConflictError, StaleClaimError)):
        w.turns.record_reply(OWNER, stale, step.id, "too late")
    with pytest.raises((ConflictError, StaleClaimError)):
        w.rig.tasks.complete(OWNER, stale.id, attempt=stale.attempts, worker="w3", output={})
    task = w.task_of(out)
    assert (task.status, task.error_code) == (TaskStatus.FAILED, "lease_expired")
    assert w.replies(cid) == [] and T.TURN_REPLIED.value not in w.kinds(cid)
    assert len(failed(w, cid)) == 1


def test_another_tenants_claim_neither_expires_nor_notifies_this_tenants_tasks() -> None:
    w = world()
    cid = w.conv(w.nano_agent).id
    out = w.send(cid)
    exhaust(w, out)
    assert w.rig.tasks.claim(OWNER_B, "wb", LEASE) is None
    assert w.task_of(out).status is TaskStatus.RUNNING  # still unsettled: B cannot touch it
    assert failed(w, cid) == []
    settle(w)
    assert len(failed(w, cid)) == 1
    assert failed(w, None, OWNER_B) == []  # nothing in B's feed


def test_a_raising_observer_does_not_break_claim_and_other_tasks_stay_claimable() -> None:
    def boom(p: Any, t: Any, c: str) -> None:
        raise RuntimeError("observer down")

    w = world(observer=boom)
    cid = w.conv(w.nano_agent).id
    out = w.send(cid)
    exhaust(w, out)
    other = w.task(w.nano_agent, "nano")
    got = settle(w)
    assert got is not None and got.id == other.id  # the claim result is unchanged
    assert w.task_of(out).status is TaskStatus.FAILED


def test_a_task_service_without_on_failed_behaves_as_before() -> None:
    w = ConvWorld(nano=[])  # the stock rig: no observer
    cid = w.conv(w.nano_agent).id
    out = w.send(cid)
    for i in range(3):
        assert w.rig.tasks.claim(OWNER, f"w{i}", LEASE) is not None
        w.rig.env.clock.advance(seconds=LEASE + 1)
    assert settle(w) is None
    assert w.task_of(out).status is TaskStatus.FAILED
    assert failed(w, cid) == []


def test_an_expired_task_with_attempts_left_is_requeued_and_later_completes_with_one_reply() -> (
    None
):
    w = world(nano=[say("here you go")])
    cid = w.conv(w.nano_agent).id
    out = w.send(cid)
    assert w.rig.tasks.claim(OWNER, "w1", LEASE) is not None
    w.rig.env.clock.advance(seconds=LEASE + 1)
    report = w.run()  # claims the lapsed task as attempt 2 and runs it
    assert report.outcome == "completed"
    assert w.task_of(out).status is TaskStatus.COMPLETED
    assert [m.content for m in w.replies(cid)] == ["here you go"]
    assert w.kinds(cid).count(T.TURN_REPLIED.value) == 1 and failed(w, cid) == []


def test_a_failing_approval_sweep_still_leaves_the_lease_expired_turn_failed_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    w = world()
    cid = w.conv(w.nano_agent).id
    out = w.send(cid)
    exhaust(w, out)
    repo = w.rig.env.task_repo
    real = repo.expire_approvals

    def broken(principal: Any) -> Any:
        raise RuntimeError("approval sweep down")

    monkeypatch.setattr(repo, "expire_approvals", broken)
    with pytest.raises(RuntimeError):
        settle(w)
    assert len(failed(w, cid)) == 1  # notified before the approval sweep ran
    monkeypatch.setattr(repo, "expire_approvals", real)
    assert settle(w) is None
    assert len(failed(w, cid)) == 1


def test_a_task_failed_because_its_agent_was_disabled_also_tells_the_conversation() -> None:
    from app.agents.models import AgentUpdate
    from app.agents.service import AgentService

    w = world()
    cid = w.conv(w.nano_agent).id
    out = w.send(cid)
    AgentService(w.rig.env.agents).update(OWNER, w.nano_agent, AgentUpdate(enabled=False))
    assert settle(w) is None  # the claim fails the task instead of running it
    task = w.task_of(out)
    assert (task.status, task.error_code) == (TaskStatus.FAILED, "agent_unavailable")
    [ev] = failed(w, cid)
    assert ev.task_id == out.task_id and ev.data == {"code": "agent_unavailable"}
    assert settle(w) is None and len(failed(w, cid)) == 1  # and never twice
