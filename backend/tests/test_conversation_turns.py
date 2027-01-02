# ruff: noqa: E501
"""Conversational turns end to end, offline: ``TurnService`` + the REAL ``TaskRunner``, sandbox,
executor, task service, usage and escalation over the in-memory stores. Only the model providers
are scripted. Written against the agreed spec (conversation-spec.md), not against the code."""

import threading
from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from app.agents.models import AgentUpdate
from app.core.security.contracts import (
    PermissionDeniedError,
    TenantNotFoundError,
    TenantPrincipal,
)
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.execution.escalation import ESCALATION_TOOL
from app.execution.runner import TaskRunner
from app.llm.contracts import ModelError
from app.llm.fake import ScriptedProvider
from app.memory.models import (
    MAX_MESSAGE,
    Conversation,
    ConversationCreate,
    ConversationEvent,
    ConversationEventType,
    Message,
    MessageRole,
    TurnCreate,
    TurnOut,
)
from app.memory.repository import InMemoryRepository as InMemoryMemoryRepository
from app.memory.repository import StaleClaimError
from app.memory.service import MemoryService
from app.memory.turns import TurnService
from app.skills.errors import ConflictError
from app.tasks.models import Task, TaskCancel, TaskStatus
from app.tasks.service import TaskService
from tests.sandbox_support import claim_holds
from tests.test_connectors import MEMBER, OWNER, OWNER_B, VIEWER
from tests.test_escalation import World, children, escalate, say

ALIASES: dict[str, str] = {"nano": "nano", "worker": "worker", "boss": "boss"}
T = ConversationEventType
CUSTOMER_TEXT = "Hi, where is my order 4711?"


class ConvWorld(World):
    """The escalation rig, with a ``TurnService`` as the runner's conversation recorder."""

    def __init__(
        self,
        nano: list[Any],
        worker: list[Any] | None = None,
        boss: list[Any] | None = None,
        recorder: Any = None,
        **policy: Any,
    ) -> None:
        super().__init__(nano, worker, boss, **policy)
        e = self.rig.env
        # the memory store checks the claim a reply is fenced on, as PostgreSQL does in the insert
        self.memory = MemoryService(
            InMemoryMemoryRepository(
                e.clock.now, claim_check=claim_holds(e.task_repo, e.clock.now)
            ),
            e.agents,
            e.clock.now,
        )
        self.rig.tasks = TaskService(e.task_repo, e.agents, e.skills, self.memory)
        self.turns = TurnService(self.memory, self.rig.tasks)
        self.runner = TaskRunner(
            self.rig.tasks,
            self.rig.executor,
            self.rig.sandbox,
            usage=self.usage,
            model=self.gateway,
            escalation=self.policy,
            conversations=recorder(self.turns) if recorder else self.turns,
        )

    def conv(
        self,
        agent: UUID | None = None,
        who: TenantPrincipal = OWNER,
        subject: str | None = "cust-1",
    ) -> Conversation:
        return self.memory.create_conversation(
            who, ConversationCreate(agent_id=agent, subject_ref=subject)
        )

    def send(
        self,
        cid: UUID,
        text: str = CUSTOMER_TEXT,
        who: TenantPrincipal = OWNER,
        role: str = "customer",
        key: str | None = None,
        aliases: Any = ALIASES,
    ) -> TurnOut:
        body = TurnCreate(content=text, role=role, idempotency_key=key)
        return self.turns.send_turn(who, cid, body, aliases)

    def msgs(self, cid: UUID, who: TenantPrincipal = OWNER) -> list[Message]:
        return self.memory.messages(who, cid, 200, None)

    def replies(self, cid: UUID) -> list[Message]:
        return [m for m in self.msgs(cid) if m.role is MessageRole.AGENT]

    def events(self, cid: UUID | None, after: int = 0, limit: int = 500) -> list[ConversationEvent]:
        return self.turns.events(OWNER, cid, after, limit)

    def kinds(self, cid: UUID | None) -> list[str]:
        return [e.type.value for e in self.events(cid)]

    def claim_for(self, out: TurnOut, worker: str = "w1", lease: int = 60) -> Task:
        """The turn's task as the claiming worker holds it (what the runner passes on)."""
        claimed = self.rig.tasks.claim(OWNER, worker, lease)
        assert claimed is not None and claimed.id == out.task_id
        return claimed

    def task_of(self, out: TurnOut) -> Task:
        assert out.task_id is not None
        return self.rig.tasks.get(OWNER, out.task_id)


def hammer(count: int, work: Callable[[int], Any]) -> list[Any]:
    """Run ``work(i)`` in ``count`` threads released together; results (or exceptions) in order."""
    barrier = threading.Barrier(count)
    out: list[Any] = [None] * count

    def go(i: int) -> None:
        barrier.wait()
        try:
            out[i] = work(i)
        except BaseException as error:  # noqa: BLE001 - reported to the test
            out[i] = error

    pool = [threading.Thread(target=go, args=(i,)) for i in range(count)]
    for t in pool:
        t.start()
    for t in pool:
        t.join(timeout=60)
    return out


# ------------------------------------------------------------------------------ the happy path


def test_a_turn_is_answered_and_the_reply_is_stored_exactly_once() -> None:
    w = ConvWorld(nano=[say("It ships tomorrow.")])
    cid = w.conv(w.nano_agent).id
    out = w.send(cid)
    assert (out.replayed, out.message.role, out.message.content) == (
        False,
        MessageRole.CUSTOMER,
        CUSTOMER_TEXT,
    )
    task = w.task_of(out)
    assert (task.conversation_id, task.agent_id, task.subject_ref, task.tool_scope) == (
        cid,
        w.nano_agent,
        "cust-1",
        [],
    )
    assert task.status is TaskStatus.QUEUED and task.title.startswith("Reply: ")
    assert task.idempotency_key == f"turn:{out.message.id}"
    assert w.kinds(cid) == [T.CREATED, T.MESSAGE_ADDED, T.TURN_REQUESTED]
    assert w.run().outcome == "completed"
    stored = w.msgs(cid)
    assert [(m.seq, m.role, m.content) for m in stored] == [
        (1, MessageRole.CUSTOMER, CUSTOMER_TEXT),
        (2, MessageRole.AGENT, "It ships tomorrow."),
    ]
    step = w.rig.tasks.steps(OWNER, task.id)[0]
    reply = stored[1]
    assert (reply.agent_id, reply.task_id, reply.step_id) == (w.nano_agent, task.id, step.id)
    assert w.kinds(cid) == [
        T.CREATED,
        T.MESSAGE_ADDED,
        T.TURN_REQUESTED,
        T.MESSAGE_ADDED,
        T.TURN_REPLIED,
    ]
    replied = w.events(cid)[-1]
    assert (replied.task_id, replied.message_id) == (task.id, reply.id)
    requested = w.events(cid)[2]
    assert (requested.task_id, requested.message_id) == (task.id, out.message.id)
    assert w.run().outcome == "idle"  # nothing re-runs, nothing is stored again
    assert len(w.replies(cid)) == 1 and w.kinds(cid).count(T.TURN_REPLIED) == 1
    # the model was asked with the customer's words, and no connector tool was ever offered
    sent = w.providers["p-nano"].requests[0]
    assert sent.turns[0].text == CUSTOMER_TEXT
    assert [t.name for t in sent.tools] == [ESCALATION_TOOL]


def test_events_never_carry_message_content_or_secrets() -> None:
    w = ConvWorld(nano=[say("SECRET-ANSWER-9")])
    cid = w.conv(w.nano_agent).id
    w.send(cid, "SECRET-QUESTION-7")
    w.run()
    blob = " ".join(repr(e.model_dump()) for e in w.events(cid))
    assert "SECRET-QUESTION-7" not in blob and "SECRET-ANSWER-9" not in blob


def test_a_later_turn_sees_the_conversation_so_far_as_quoted_context() -> None:
    w = ConvWorld(nano=[say("first answer"), say("second answer")])
    cid = w.conv(w.nano_agent).id
    w.send(cid, "ZEBRA-FIRST-QUESTION")
    w.run()
    w.send(cid, "and the second one?")
    w.run()
    second = w.providers["p-nano"].requests[1]
    assert "ZEBRA-FIRST-QUESTION" in second.system and "first answer" in second.system
    assert [m.content for m in w.replies(cid)] == ["first answer", "second answer"]


def test_a_staff_turn_works_and_the_role_is_kept() -> None:
    w = ConvWorld(nano=[say("noted")])
    cid = w.conv(w.nano_agent).id
    out = w.send(cid, "please refund", who=MEMBER, role="staff")
    assert out.message.role is MessageRole.STAFF and out.task_id is not None
    assert w.run(MEMBER).outcome == "completed"
    assert [m.role for m in w.msgs(cid, MEMBER)] == [MessageRole.STAFF, MessageRole.AGENT]


# ------------------------------------------------------------------------------ escalation


def test_an_escalated_turn_is_answered_by_the_child_and_never_by_the_parent() -> None:
    ask = escalate("needs reasoning", "analyse the contract")
    ask = ask.model_copy(update={"text": "PARENT-DRAFT let me hand this over"})
    w = ConvWorld(nano=[ask], worker=[say("analysis done")])
    cid = w.conv(w.nano_agent).id
    out = w.send(cid)
    assert w.run().outcome == "completed"  # the nano parent hands over
    assert w.replies(cid) == [] and T.TURN_REPLIED not in w.kinds(cid)
    [child] = children(w, w.task_of(out).id)
    assert child.conversation_id == cid and child.tool_scope == []
    assert w.run().outcome == "completed"  # the child answers
    [reply] = w.replies(cid)
    assert (reply.content, reply.agent_id, reply.task_id) == (
        "analysis done",
        w.worker_agent,
        child.id,
    )
    assert "PARENT-DRAFT" not in " ".join(m.content for m in w.msgs(cid))
    assert w.kinds(cid) == [
        T.CREATED,
        T.MESSAGE_ADDED,
        T.TURN_REQUESTED,
        T.MESSAGE_ADDED,
        T.TURN_REPLIED,
    ]
    assert w.events(cid)[-1].task_id == child.id
    assert w.run().outcome == "idle"
    assert len(w.replies(cid)) == 1


def test_a_denied_escalation_lets_nano_answer_itself_once() -> None:
    w = ConvWorld(nano=[escalate(), say("i will manage")])
    w.targets = {}
    cid = w.conv(w.nano_agent).id
    w.send(cid)
    assert w.run().outcome == "completed"
    assert [m.content for m in w.replies(cid)] == ["i will manage"]
    assert w.kinds(cid).count(T.TURN_REPLIED) == 1


# ------------------------------------------------------------------------------ retries


def test_a_retried_step_never_duplicates_the_reply() -> None:
    w = ConvWorld(nano=[ModelError("rate_limited", True), say("second try")])
    cid = w.conv(w.nano_agent).id
    out = w.send(cid)
    first = w.run()
    assert (first.outcome, first.error_code) == ("retrying", "rate_limited")
    assert (
        w.replies(cid) == []
        and T.TURN_REPLIED not in w.kinds(cid)
        and T.TURN_FAILED not in w.kinds(cid)
    )
    w.rig.env.clock.advance(seconds=60)
    assert w.run().outcome == "completed"
    assert [m.content for m in w.replies(cid)] == ["second try"]
    assert w.kinds(cid).count(T.TURN_REPLIED) == 1 and w.task_of(out).attempts == 2
    assert w.run().outcome == "idle"


class _Flaky:
    """Wraps the real recorder: fail the first reply, either before or after it is stored."""

    def __init__(self, inner: TurnService, after_store: bool) -> None:
        self.inner, self.after_store, self.failed = inner, after_store, False

    def record_reply(
        self, principal: TenantPrincipal, task: Task, step_id: UUID, text: str
    ) -> None:
        if not self.after_store and not self.failed:
            self.failed = True
            raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
        self.inner.record_reply(principal, task, step_id, text)
        if self.after_store and not self.failed:
            self.failed = True  # committed, then the connection died before the caller heard back
            raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)

    def record_failure(self, principal: TenantPrincipal, task: Task, code: str) -> None:
        self.inner.record_failure(principal, task, code)


@pytest.mark.parametrize("after_store", [False, True])
def test_a_storage_outage_while_replying_retries_without_duplicating(after_store: bool) -> None:
    w = ConvWorld(
        nano=[say("same answer"), say("same answer")],
        recorder=lambda turns: _Flaky(turns, after_store),
    )
    cid = w.conv(w.nano_agent).id
    w.send(cid)
    first = w.run()
    assert (first.outcome, first.error_code) == ("retrying", "conversation_unavailable")
    assert len(w.replies(cid)) == (1 if after_store else 0)
    w.rig.env.clock.advance(seconds=60)
    assert w.run().outcome == "completed"
    assert [m.content for m in w.replies(cid)] == ["same answer"]
    assert w.kinds(cid).count(T.TURN_REPLIED) == 1 and w.kinds(cid).count(T.MESSAGE_ADDED) == 2


def test_record_reply_is_safe_to_call_repeatedly_and_concurrently() -> None:
    w = ConvWorld(nano=[])
    cid = w.conv(w.nano_agent).id
    task = w.claim_for(w.send(cid))
    step = w.rig.tasks.steps(OWNER, task.id)[0]
    for _ in range(3):
        w.turns.record_reply(OWNER, task, step.id, "hello")
    assert len(w.replies(cid)) == 1 and w.kinds(cid).count(T.TURN_REPLIED) == 1
    w.turns.record_reply(OWNER, task, step.id, "a different text")  # already answered: no error
    assert [m.content for m in w.replies(cid)] == ["hello"]  # the original is never rewritten
    assert w.kinds(cid).count(T.TURN_REPLIED) == 1
    # a brand new (task, step) racing from many threads still stores one reply and one event
    t2 = w.claim_for(w.send(cid, "another question"), worker="w2")
    s2 = w.rig.tasks.steps(OWNER, t2.id)[0]
    results = hammer(8, lambda i: w.turns.record_reply(OWNER, t2, s2.id, "parallel answer"))
    assert all(r is None for r in results), results
    assert [m.content for m in w.replies(cid)].count("parallel answer") == 1
    assert w.kinds(cid).count(T.TURN_REPLIED) == 2


def test_blank_replies_are_ignored_and_long_ones_are_truncated_to_the_message_limit() -> None:
    w = ConvWorld(nano=[])
    cid = w.conv(w.nano_agent).id
    task = w.claim_for(w.send(cid))
    step = w.rig.tasks.steps(OWNER, task.id)[0]
    w.turns.record_reply(OWNER, task, step.id, "   \n ")
    assert w.replies(cid) == [] and T.TURN_REPLIED not in w.kinds(cid)
    w.turns.record_reply(OWNER, task, step.id, "x" * (MAX_MESSAGE + 500))
    [reply] = w.replies(cid)
    assert reply.content == "x" * MAX_MESSAGE


# ------------------------------------------------------------------------------ the reply is fenced on the claim


def _nothing_stored(w: ConvWorld, cid: UUID) -> None:
    assert w.replies(cid) == [] and T.TURN_REPLIED not in w.kinds(cid)


def test_a_reply_for_an_unclaimed_task_is_refused_and_stores_nothing() -> None:
    w = ConvWorld(nano=[])
    cid = w.conv(w.nano_agent).id
    task = w.task_of(w.send(cid))  # queued, nobody holds it
    assert task.claimed_by is None
    step = w.rig.tasks.steps(OWNER, task.id)[0]
    with pytest.raises(ConflictError):
        w.turns.record_reply(OWNER, task, step.id, "uninvited")
    _nothing_stored(w, cid)


def test_a_worker_whose_lease_lapsed_cannot_store_a_reply() -> None:
    w = ConvWorld(nano=[])
    cid = w.conv(w.nano_agent).id
    task = w.claim_for(w.send(cid), lease=60)
    step = w.rig.tasks.steps(OWNER, task.id)[0]
    w.rig.env.clock.advance(seconds=61)
    with pytest.raises(StaleClaimError):
        w.turns.record_reply(OWNER, task, step.id, "too late")
    _nothing_stored(w, cid)


def test_a_cancelled_tasks_reply_is_refused() -> None:
    w = ConvWorld(nano=[])
    cid = w.conv(w.nano_agent).id
    task = w.claim_for(w.send(cid))
    step = w.rig.tasks.steps(OWNER, task.id)[0]
    w.rig.tasks.cancel(OWNER, task.id, TaskCancel(reason="stop"))
    with pytest.raises(StaleClaimError):
        w.turns.record_reply(OWNER, task, step.id, "after cancel")
    _nothing_stored(w, cid)


def test_a_taken_over_task_accepts_only_the_live_workers_reply() -> None:
    w = ConvWorld(nano=[])
    cid = w.conv(w.nano_agent).id
    stale = w.claim_for(w.send(cid), worker="w1", lease=60)
    step = w.rig.tasks.steps(OWNER, stale.id)[0]
    w.rig.env.clock.advance(seconds=61)
    live = w.rig.tasks.claim(OWNER, "w2", 60)
    assert live is not None and live.id == stale.id and live.attempts == stale.attempts + 1
    with pytest.raises(StaleClaimError):  # w1 wakes up after w2 took over
        w.turns.record_reply(OWNER, stale, step.id, "stale answer")
    _nothing_stored(w, cid)
    w.turns.record_reply(OWNER, live, step.id, "live answer")
    w.turns.record_reply(OWNER, live, step.id, "live answer")
    assert [m.content for m in w.replies(cid)] == ["live answer"]
    assert w.kinds(cid).count(T.TURN_REPLIED) == 1
    with pytest.raises(StaleClaimError):  # and the stale worker still cannot add anything
        w.turns.record_reply(OWNER, stale, step.id, "live answer")


class _Hooked(ScriptedProvider):
    """Runs one callback inside the first model call, to model what happens mid-run."""

    def __init__(self, hook: Callable[[], object], *script: Any) -> None:
        super().__init__(*script)
        self._hook: Callable[[], object] | None = hook

    def complete(self, request: Any) -> Any:
        hook, self._hook = self._hook, None
        if hook is not None:
            hook()
        return super().complete(request)


def test_a_stale_runner_loses_its_claim_without_posting_and_the_takeover_answers_once() -> None:
    w = ConvWorld(nano=[])
    takeover: list[Any] = []

    def lapse_and_take_over() -> None:
        w.rig.env.clock.advance(seconds=61)  # w1's lease lapses mid model call
        takeover.append(w.runner.run_once(OWNER, "w2"))  # w2 claims attempt 2 and runs it all

    # the nested (w2) call consumes the first scripted answer, the stale (w1) call the second
    w.providers["p-nano"] = _Hooked(lapse_and_take_over, say("live answer"), say("stale answer"))
    cid = w.conv(w.nano_agent).id
    out = w.send(cid)
    stale = w.run()  # w1
    assert (stale.outcome, stale.attempt) == ("lost_claim", 1)
    assert takeover[0].outcome == "completed" and takeover[0].attempt == 2
    assert [m.content for m in w.replies(cid)] == ["live answer"]
    assert w.kinds(cid).count(T.TURN_REPLIED) == 1 and T.TURN_FAILED not in w.kinds(cid)
    assert w.task_of(out).status is TaskStatus.COMPLETED
    assert w.run().outcome == "idle"


def test_a_task_cancelled_mid_run_posts_no_reply() -> None:
    w = ConvWorld(nano=[])
    cid = w.conv(w.nano_agent).id
    out = w.send(cid)
    task_id = out.task_id
    assert task_id is not None
    w.providers["p-nano"] = _Hooked(
        lambda: w.rig.tasks.cancel(OWNER, task_id, TaskCancel(reason="stop")), say("never posted")
    )
    assert w.run().outcome == "lost_claim"
    assert w.task_of(out).status is TaskStatus.CANCELLED
    _nothing_stored(w, cid)
    assert w.run().outcome == "idle"


def test_a_task_without_a_conversation_records_nothing_anywhere() -> None:
    w = ConvWorld(nano=[say("plain answer")])
    cid = w.conv(w.nano_agent).id  # exists, but the task is not tied to it
    plain = w.task(w.nano_agent, "nano")
    before = w.kinds(None)
    assert w.run().outcome == "completed"
    step = w.rig.tasks.steps(OWNER, plain.id)[0]
    w.turns.record_reply(OWNER, w.rig.tasks.get(OWNER, plain.id), step.id, "plain answer")
    w.turns.record_failure(OWNER, w.rig.tasks.get(OWNER, plain.id), "boom")
    assert w.msgs(cid) == [] and w.kinds(None) == before


# ------------------------------------------------------------------------------ failures


def test_a_permanent_failure_is_recorded_once_per_task_and_code() -> None:
    w = ConvWorld(nano=[ModelError("invalid_request", False)])
    cid = w.conv(w.nano_agent).id
    out = w.send(cid)
    report = w.run()
    assert (report.outcome, report.error_code) == ("failed", "invalid_request")
    failed = [e for e in w.events(cid) if e.type is T.TURN_FAILED]
    assert [(e.task_id, e.data) for e in failed] == [(out.task_id, {"code": "invalid_request"})]
    assert w.replies(cid) == [] and w.kinds(cid)[-1] == T.TURN_FAILED
    task = w.task_of(out)
    w.turns.record_failure(OWNER, task, "invalid_request")  # same pair: deduped
    assert len([e for e in w.events(cid) if e.type is T.TURN_FAILED]) == 1
    w.turns.record_failure(OWNER, task, "other_code")  # a different code is a new fact
    assert [e.data["code"] for e in w.events(cid) if e.type is T.TURN_FAILED] == [
        "invalid_request",
        "other_code",
    ]


def test_retry_exhaustion_records_one_failure_and_no_reply() -> None:
    w = ConvWorld(
        nano=[ModelError("rate_limited", True)] * 3, failure_codes=frozenset()
    )  # plain retries
    cid = w.conv(w.nano_agent).id
    w.send(cid)
    for _ in range(3):
        w.run()
        w.rig.env.clock.advance(seconds=600)
    assert w.run().outcome == "idle"
    assert [e.data for e in w.events(cid) if e.type is T.TURN_FAILED] == [{"code": "rate_limited"}]
    assert w.replies(cid) == []


def test_concurrent_failure_records_for_one_task_and_code_write_one_event() -> None:
    w = ConvWorld(nano=[])
    cid = w.conv(w.nano_agent).id
    task = w.task_of(w.send(cid))
    results = hammer(10, lambda i: w.turns.record_failure(OWNER, task, "boom"))
    assert all(r is None for r in results), results
    assert [e.data for e in w.events(cid) if e.type is T.TURN_FAILED] == [{"code": "boom"}]


# ------------------------------------------------------------------------------ idempotent sends


def test_a_replayed_send_returns_the_same_message_and_task_and_writes_nothing_new() -> None:
    w = ConvWorld(nano=[say("answer")])
    cid = w.conv(w.nano_agent).id
    one = w.send(cid, key="client-retry-1")
    events = w.kinds(cid)
    two = w.send(cid, key="client-retry-1")
    assert (one.replayed, two.replayed) == (False, True)
    assert (two.message.id, two.message.seq, two.task_id) == (
        one.message.id,
        one.message.seq,
        one.task_id,
    )
    assert w.kinds(cid) == events and len(w.msgs(cid)) == 1
    assert len(w.rig.tasks.list_tasks(OWNER)) == 1
    w.run()
    three = w.send(cid, key="client-retry-1")  # even after the task finished and was answered
    assert (three.replayed, three.task_id, three.message.id) == (True, one.task_id, one.message.id)
    assert len(w.msgs(cid)) == 2 and len(w.replies(cid)) == 1
    assert w.kinds(cid).count(T.TURN_REQUESTED) == 1 and len(w.rig.tasks.list_tasks(OWNER)) == 1


def test_an_idempotency_key_reused_for_other_content_or_role_is_a_conflict() -> None:
    w = ConvWorld(nano=[])
    cid = w.conv(w.nano_agent).id
    w.send(cid, "first", key="k1")
    with pytest.raises(ConflictError):
        w.send(cid, "different", key="k1")
    with pytest.raises(ConflictError):
        w.send(cid, "first", key="k1", role="staff")
    assert len(w.msgs(cid)) == 1 and len(w.rig.tasks.list_tasks(OWNER)) == 1


def test_the_same_key_in_another_conversation_is_independent_and_no_key_never_dedupes() -> None:
    w = ConvWorld(nano=[])
    a, b = w.conv(w.nano_agent).id, w.conv(w.nano_agent).id
    one, two = w.send(a, "same", key="k"), w.send(b, "same", key="k")
    assert one.message.id != two.message.id and not one.replayed and not two.replayed
    x, y = w.send(a, "no key"), w.send(a, "no key")
    assert x.message.id != y.message.id and x.task_id != y.task_id and not y.replayed
    assert [m.seq for m in w.msgs(a)] == [1, 2, 3]


@pytest.mark.parametrize(
    "bad",
    [
        {"content": "   "},
        {"content": ""},
        {"content": "x", "role": "agent"},
        {"content": "x", "role": "system"},
        {"content": "x", "idempotency_key": "has space"},
        {"content": "x", "idempotency_key": "k" * 129},
        {"content": "x", "tenant_id": str(OWNER.tenant.tenant_id)},
        {"content": "x", "tool_scope": ["gmail.search_messages"]},
        {"content": "x" * (MAX_MESSAGE + 1)},
    ],
)
def test_the_turn_body_is_strict(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        TurnCreate.model_validate(bad)


# ------------------------------------------------------------------------------ no agent / no alias


def test_a_conversation_without_an_agent_just_stores_the_message() -> None:
    w = ConvWorld(nano=[])
    cid = w.conv(None).id
    out = w.send(cid)
    assert out.task_id is None and out.replayed is False
    assert w.kinds(cid) == [T.CREATED, T.MESSAGE_ADDED]
    assert w.rig.tasks.list_tasks(OWNER) == []


@pytest.mark.parametrize("aliases", [None, {}, {"worker": "worker", "boss": "boss"}])
def test_no_alias_for_the_agents_tier_stores_the_message_and_creates_no_task(aliases: Any) -> None:
    w = ConvWorld(nano=[])
    cid = w.conv(w.nano_agent).id
    out = w.send(cid, aliases=aliases)
    assert out.task_id is None
    assert [m.content for m in w.msgs(cid)] == [CUSTOMER_TEXT]
    assert w.kinds(cid) == [T.CREATED, T.MESSAGE_ADDED]
    assert w.rig.tasks.list_tasks(OWNER) == []


def test_a_disabled_agent_stores_the_message_without_a_task_and_without_an_error() -> None:
    w = ConvWorld(nano=[])
    cid = w.conv(w.nano_agent).id
    w.rig.env.agents.update(OWNER, w.nano_agent, AgentUpdate(enabled=False))
    out = w.send(cid)
    assert out.task_id is None and len(w.msgs(cid)) == 1
    assert w.kinds(cid) == [T.CREATED, T.MESSAGE_ADDED]


def test_the_turn_service_works_without_a_task_service() -> None:
    w = ConvWorld(nano=[])
    cid = w.conv(w.nano_agent).id
    out = TurnService(w.memory).send_turn(OWNER, cid, TurnCreate(content="hello"), ALIASES)
    assert out.task_id is None and len(w.msgs(cid)) == 1


def test_a_turn_task_never_gets_tools_even_when_the_agent_holds_grants_and_skills() -> None:
    w = ConvWorld(nano=[], worker=[say("no tools needed")])
    # the gmail rig's agent has a granted connection and a skill with tools; it is a worker-tier agent
    gmail_agent = w.rig.agent
    cid = w.conv(gmail_agent).id
    out = w.send(cid)
    assert w.task_of(out).tool_scope == []
    assert w.run().outcome == "completed"
    assert w.providers["p-worker"].requests[0].tools == ()
    assert w.rig.env.gmail_calls() == [] and w.rig.env.repo._executions == []
    assert [m.content for m in w.replies(cid)] == ["no tools needed"]


# ------------------------------------------------------------------------------ authorization


def test_a_viewer_can_neither_send_nor_read_events_and_nothing_is_written() -> None:
    w = ConvWorld(nano=[])
    cid = w.conv(w.nano_agent).id
    before = w.kinds(cid)
    with pytest.raises(PermissionDeniedError):
        w.send(cid, who=VIEWER)
    with pytest.raises(PermissionDeniedError):
        w.turns.events(VIEWER, cid, 0, 10)
    assert w.kinds(cid) == before and w.msgs(cid) == [] and w.rig.tasks.list_tasks(OWNER) == []


def test_an_unknown_conversation_is_not_found() -> None:
    w = ConvWorld(nano=[])
    ghost = UUID(int=12345)
    with pytest.raises(TenantNotFoundError):
        w.send(ghost)
    with pytest.raises(TenantNotFoundError):
        w.turns.events(OWNER, ghost, 0, 10)


def test_tenants_never_see_or_touch_each_others_conversations_and_events() -> None:
    w = ConvWorld(nano=[say("a-answer")])
    a = w.conv(w.nano_agent).id
    out = w.send(a)
    b = w.memory.create_conversation(OWNER_B, ConversationCreate()).id
    w.turns.send_turn(OWNER_B, b, TurnCreate(content="tenant b secret"), ALIASES)
    with pytest.raises(TenantNotFoundError):
        w.send(a, who=OWNER_B)  # B writing into A's conversation
    with pytest.raises(TenantNotFoundError):
        w.turns.events(OWNER_B, a, 0, 100)  # B reading A's conversation events
    with pytest.raises(TenantNotFoundError):
        w.turns.events(OWNER, b, 0, 100)  # and A reading B's
    feed_a, feed_b = w.events(None), w.turns.events(OWNER_B, None, 0, 500)
    assert {e.conversation_id for e in feed_a} == {a} and {e.conversation_id for e in feed_b} == {b}
    assert all(e.tenant_id == OWNER.tenant.tenant_id for e in feed_a)
    assert [e.type for e in feed_b] == [T.CREATED, T.MESSAGE_ADDED]
    assert w.msgs(a) and len(w.msgs(a)) == 1
    # a runner-side write with another tenant's principal cannot land in A's conversation
    task = w.task_of(out)
    step = w.rig.tasks.steps(OWNER, task.id)[0]
    try:
        w.turns.record_reply(OWNER_B, task, step.id, "forged reply")
    except (TenantNotFoundError, PermissionDeniedError, ConflictError):
        pass
    assert w.msgs(a) == [w.msgs(a)[0]] and w.kinds(a).count(T.TURN_REPLIED) == 0
    try:
        w.turns.record_failure(OWNER_B, task, "forged")
    except (TenantNotFoundError, PermissionDeniedError, ConflictError):
        pass
    assert T.TURN_FAILED not in w.kinds(a)


# ------------------------------------------------------------------------------ ordering and cursors


def test_events_are_ascending_and_the_cursor_returns_each_event_exactly_once() -> None:
    w = ConvWorld(nano=[say("one"), say("two")])
    a, b = w.conv(w.nano_agent).id, w.conv(w.nano_agent).id
    w.send(a, "q1")
    w.send(b, "q2")
    w.run()
    w.run()
    everything = w.events(None)
    seqs = [e.seq for e in everything]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs) and len(seqs) == 10
    assert {e.conversation_id for e in everything} == {a, b}
    # per-conversation feeds are the tenant feed filtered, in the same order
    assert [e.seq for e in w.events(a)] == [e.seq for e in everything if e.conversation_id == a]
    # page through with a small limit: no duplicate, no gap
    cursor, seen = 0, []
    while True:
        page = w.events(None, cursor, 3)
        assert len(page) <= 3
        if not page:
            break
        seen += [e.seq for e in page]
        cursor = page[-1].seq
    assert seen == seqs
    assert w.events(None, seqs[-1]) == []  # nothing after the last
    assert [e.seq for e in w.events(None, seqs[3])] == seqs[4:]  # strictly after
    w.send(a, "q3")
    fresh = w.events(None, seqs[-1])
    assert [e.type for e in fresh] == [T.MESSAGE_ADDED, T.TURN_REQUESTED]
    assert min(e.seq for e in fresh) > seqs[-1]


def test_message_provenance_and_order_survive_interleaved_conversations() -> None:
    w = ConvWorld(nano=[say("A1"), say("B1"), say("A2")])
    a, b = w.conv(w.nano_agent).id, w.conv(w.nano_agent).id
    w.send(a, "qa1")
    w.send(b, "qb1")
    w.send(a, "qa2")
    for _ in range(3):
        w.run()
    assert [m.seq for m in w.msgs(a)] == [1, 2, 3, 4] and [m.seq for m in w.msgs(b)] == [1, 2]
    assert sorted(m.content for m in w.replies(a)) == ["A1", "A2"] or len(w.replies(a)) == 2
    assert len(w.replies(b)) == 1
    for m in w.replies(a) + w.replies(b):
        assert m.task_id is not None and m.step_id is not None


# ------------------------------------------------------------------------------ concurrency


def test_concurrent_sends_get_distinct_contiguous_sequence_numbers_and_one_task_each() -> None:
    w = ConvWorld(nano=[])
    cid = w.conv(w.nano_agent).id
    results = hammer(12, lambda i: w.send(cid, f"parallel {i}"))
    assert all(isinstance(r, TurnOut) for r in results), results
    assert sorted(m.seq for m in w.msgs(cid)) == list(range(1, 13))
    assert len({r.message.id for r in results}) == 12 and len({r.task_id for r in results}) == 12
    kinds = w.kinds(cid)
    assert kinds.count(T.MESSAGE_ADDED) == 12 and kinds.count(T.TURN_REQUESTED) == 12
    seqs = [e.seq for e in w.events(cid)]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    assert len(w.rig.tasks.list_tasks(OWNER)) == 12


def test_concurrent_duplicate_idempotency_keys_store_one_message_one_task_one_event_set() -> None:
    w = ConvWorld(nano=[say("answer")])
    cid = w.conv(w.nano_agent).id
    results = hammer(10, lambda i: w.send(cid, "same retry", key="dup-key"))
    assert all(isinstance(r, TurnOut) for r in results), results
    assert len({r.message.id for r in results}) == 1 and len({r.task_id for r in results}) == 1
    assert [r.replayed for r in results].count(False) == 1
    assert len(w.msgs(cid)) == 1 and len(w.rig.tasks.list_tasks(OWNER)) == 1
    kinds = w.kinds(cid)
    assert kinds.count(T.MESSAGE_ADDED) == 1 and kinds.count(T.TURN_REQUESTED) == 1
    assert w.run().outcome == "completed" and len(w.replies(cid)) == 1


def test_two_runners_never_store_two_replies_for_one_turn() -> None:
    w = ConvWorld(nano=[say("only once"), say("only once")])
    cid = w.conv(w.nano_agent).id
    w.send(cid)
    outcomes = hammer(2, lambda i: w.runner.run_once(OWNER, f"w{i}"))
    assert all(not isinstance(o, BaseException) for o in outcomes), outcomes
    assert len(w.replies(cid)) == 1 and w.kinds(cid).count(T.TURN_REPLIED) == 1


def test_deleting_a_conversation_removes_its_turn_state_for_the_owner_only() -> None:
    w = ConvWorld(nano=[say("bye")])
    cid = w.conv(w.nano_agent).id
    w.send(cid)
    with pytest.raises(PermissionDeniedError):
        w.memory.delete_conversation(MEMBER, cid)
    w.memory.delete_conversation(OWNER, cid)
    with pytest.raises(TenantNotFoundError):
        w.turns.events(OWNER, cid, 0, 10)
    assert [e for e in w.events(None) if e.conversation_id == cid] == []  # no orphaned events leak


def test_the_first_turn_names_an_unnamed_chat_and_a_failure_to_name_it_is_silent() -> None:
    w = ConvWorld(nano=[])
    cid = w.conv().id
    w.send(cid, "What does a haircut cost?\nThanks")
    w.send(cid, "And on Sunday?")
    assert w.memory.get_conversation(OWNER, cid).title == "What does a haircut cost?"

    def refuse(*_: Any, **__: Any) -> None:  # the right to change the name is not there yet
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)

    w.memory._repo.rename_conversation = refuse  # type: ignore[method-assign]
    other = w.conv().id
    w.send(other, "Hello")
    assert w.memory.get_conversation(OWNER, other).title is None and len(w.msgs(other)) == 1
