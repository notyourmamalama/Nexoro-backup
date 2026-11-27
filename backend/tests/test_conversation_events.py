# ruff: noqa: E501
"""Conversation events, message idempotency and turns (offline): the migration text, the in-memory
repository, and ``TurnService`` over the real ``TaskService``. The real SQL runs in
``test_pg_integration.py`` (chain) and ``test_pg_conversations.py``."""

from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from app.agents.models import AgentCreate, AgentUpdate
from app.agents.repository import InMemoryAgentRepository
from app.agents.service import AgentService
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError
from app.memory import conversation_sql
from app.memory.models import (
    ConversationCreate,
    ConversationEventType,
    MessageCreate,
    MessageRole,
    MessageSource,
    TurnCreate,
)
from app.memory.repository import ClaimFence, InMemoryRepository, StaleClaimError
from app.memory.service import MemoryService
from app.memory.turns import TurnService
from app.skills.errors import ConflictError
from app.skills.repository import InMemoryRepository as InMemorySkillRepository
from app.tasks.models import TaskCancel, TaskStatus
from app.tasks.repository import InMemoryRepository as InMemoryTaskRepository
from app.tasks.service import TaskService
from tests.test_connectors import OWNER, OWNER_B, VIEWER

ALIASES = {"nano": "nano-model", "worker": "worker-model", "boss": "boss-model"}
T = ConversationEventType


class Rig:
    def __init__(self) -> None:
        self.agents = InMemoryAgentRepository()
        self.task_repo = InMemoryTaskRepository()
        self.repo = InMemoryRepository(claim_check=self._holds)
        self.memory = MemoryService(self.repo, self.agents)
        self.tasks = TaskService(
            self.task_repo, self.agents, InMemorySkillRepository(), self.memory
        )
        self.turns = TurnService(self.memory, self.tasks)

    def _holds(self, principal: Any, fence: Any) -> bool:
        task = self.task_repo.get_task(principal, fence.task_id)
        return bool(
            task
            and task.status is TaskStatus.RUNNING
            and task.claimed_by == fence.worker
            and task.attempts == fence.attempt
        )

    def agent(self, tier: str = "nano", *, enabled: bool = True) -> UUID:
        return (
            AgentService(self.agents)
            .create(OWNER, AgentCreate(name="a", instructions="x", tier=tier, enabled=enabled))
            .id
        )

    def conversation(self, agent_id: UUID | None = None) -> UUID:
        return self.memory.create_conversation(
            OWNER, ConversationCreate(agent_id=agent_id, subject_ref="cust-1")
        ).id

    def types(self, conversation: UUID | None = None, **kw: Any) -> list[str]:
        return [
            e.type.value
            for e in self.repo.list_events(OWNER, conversation_id=conversation, limit=500, **kw)
        ]


@pytest.fixture
def rig() -> Rig:
    return Rig()


def say(content: str = "hello", **kw: Any) -> MessageCreate:
    return MessageCreate(role=MessageRole.CUSTOMER, content=content, **kw)


# ---------------------------------------------------------------------------- migration text


def test_the_migration_is_append_only_exact_and_guards_its_rollback() -> None:
    up = [s.sql for s in conversation_sql.upgrade_statements()]
    down = [s.sql for s in conversation_sql.downgrade_statements()]
    text = "\n".join(up)
    assert conversation_sql.DOWN_REVISION == "tr1_0001" and conversation_sql.REVISION == "cv1_0001"
    assert "seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY" in text
    assert "FOREIGN KEY (conversation_id, tenant_id)" in text and "ON DELETE CASCADE" in text
    assert "FORCE ROW LEVEL SECURITY" in text
    assert "(tenant_id, seq)" in text and "(tenant_id, conversation_id, seq)" in text
    assert "WHERE idempotency_key IS NOT NULL" in text
    assert "WHERE dedupe_key IS NOT NULL" in text and "dedupe_key" in conversation_sql.EVENT_INSERT
    assert "txid xid8 NOT NULL DEFAULT pg_catalog.pg_current_xact_id()" in text
    assert "txid" not in conversation_sql.EVENT_INSERT  # a default only, never written by the app
    assert "CHECK ((task_id IS NULL) = (step_id IS NULL))" in text
    assert "FOREIGN KEY (task_id, tenant_id)" in text
    for event_type in ConversationEventType:
        assert f"'{event_type.value}'" in text
    # the event table cannot hold message content, and the app can never update or delete anything
    assert "content" not in conversation_sql.EVENT_INSERT
    assert not any(" UPDATE" in s and "GRANT" in s for s in up)
    assert not any("GRANT DELETE" in s for s in up)
    assert conversation_sql.MESSAGE_INSERT[-3:] == ("task_id", "step_id", "idempotency_key")
    assert (
        sum("privileges as intended" in s.label for s in conversation_sql.upgrade_statements()) == 2
    )
    guard = next(s for s in down if "downgrade refused" in s)
    assert "conversation_events" in guard and "idempotency_key IS NOT NULL" in guard
    first_guard = next(i for i, s in enumerate(down) if "downgrade refused" in s)
    assert all(
        "NO FORCE" in s for s in down[:first_guard] if s.startswith("ALTER TABLE")
    )  # the check lifts FORCE, then
    assert "FORCE ROW LEVEL SECURITY" in down[first_guard + 1]  # puts it back
    assert any("DROP TABLE nexoro.conversation_events" in s for s in down)


# ---------------------------------------------------------------------------- models


@pytest.mark.parametrize("key", ["", "has space", "x" * 129, "a/b", "é"])
def test_an_idempotency_key_is_a_small_safe_token(key: str) -> None:
    with pytest.raises(ValidationError):
        say(idempotency_key=key)
    with pytest.raises(ValidationError):
        TurnCreate(content="hi", idempotency_key=key)


def test_a_turn_is_a_customer_or_staff_message_only() -> None:
    assert TurnCreate(content="hi").role == "staff"
    for bad in ("agent", "system"):
        with pytest.raises(ValidationError):
            TurnCreate(content="hi", role=bad)
    with pytest.raises(ValidationError):
        TurnCreate(content="   ")


# ---------------------------------------------------------------------------- repository


def test_creating_and_adding_write_their_events_in_order_with_a_cursor(rig: Rig) -> None:
    c = rig.conversation()
    m = rig.repo.add_message(OWNER, c, say())
    assert m is not None and m.task_id is None and m.step_id is None
    events = rig.repo.list_events(OWNER, conversation_id=c)
    assert [e.type for e in events] == [T.CREATED, T.MESSAGE_ADDED]
    assert events[1].message_id == m.id and events[1].actor_id == OWNER.user_id
    assert events[1].data == {} and events[0].seq < events[1].seq
    assert rig.repo.list_events(OWNER, conversation_id=c, after_seq=events[0].seq) == [events[1]]
    assert rig.repo.list_events(OWNER, conversation_id=c, after_seq=events[1].seq) == []
    assert rig.repo.list_events(OWNER, conversation_id=c, limit=1) == [events[0]]


def test_the_feed_is_tenant_scoped_and_a_foreign_conversation_has_no_events(rig: Rig) -> None:
    mine = rig.conversation()
    theirs = rig.memory.create_conversation(OWNER_B, ConversationCreate()).id
    assert {e.conversation_id for e in rig.repo.list_events(OWNER, conversation_id=None)} == {mine}
    assert rig.repo.list_events(OWNER, conversation_id=theirs) == []
    assert rig.repo.append_event(OWNER, theirs, T.MESSAGE_ADDED) is None
    assert rig.repo.append_event(OWNER, uuid4(), T.MESSAGE_ADDED) is None
    with pytest.raises(TenantNotFoundError):
        rig.memory.list_events(OWNER, theirs)


def test_an_idempotent_message_is_stored_once_and_its_replay_writes_nothing(rig: Rig) -> None:
    c = rig.conversation()
    first = rig.repo.add_message_ex(OWNER, c, say(idempotency_key="k-1"))
    again = rig.repo.add_message_ex(OWNER, c, say(idempotency_key="k-1"))
    assert first is not None and again is not None
    assert first[1] is True and again[1] is False and first[0] == again[0]
    assert rig.types(c) == ["conversation.created", "message.added"]
    assert rig.repo.get_conversation(OWNER, c).message_count == 1  # type: ignore[union-attr]
    with pytest.raises(ConflictError):
        rig.repo.add_message_ex(OWNER, c, say("another text", idempotency_key="k-1"))
    with pytest.raises(ConflictError):
        rig.repo.add_message_ex(
            OWNER, c, MessageCreate(role=MessageRole.STAFF, content="hello", idempotency_key="k-1")
        )
    other = rig.conversation()  # the key is per conversation
    assert rig.repo.add_message_ex(OWNER, other, say(idempotency_key="k-1"))[1] is True  # type: ignore[index]


def test_a_message_keeps_its_task_and_step_provenance(rig: Rig) -> None:
    c, task, step = rig.conversation(), uuid4(), uuid4()
    m = rig.repo.add_message(OWNER, c, say("r"), MessageSource(task_id=task, step_id=step))
    assert m is not None and (m.task_id, m.step_id) == (task, step)
    assert rig.repo.list_events(OWNER, conversation_id=c)[-1].task_id == task
    assert rig.repo.list_events(OWNER, conversation_id=c, task_id=task)[0].message_id == m.id
    assert rig.repo.add_message(OWNER, uuid4(), say()) is None


def test_deleting_a_conversation_removes_its_events_and_keys(rig: Rig) -> None:
    c = rig.conversation()
    rig.repo.add_message(OWNER, c, say(idempotency_key="k"))
    assert rig.repo.delete_conversation(OWNER, c)
    assert rig.repo.list_events(OWNER, conversation_id=None) == []


# ---------------------------------------------------------------------------- turns


def test_a_turn_stores_the_message_and_creates_one_tool_less_task(rig: Rig) -> None:
    c = rig.conversation(rig.agent("nano"))
    turn = rig.turns.send_turn(OWNER, c, TurnCreate(content="Where is my order?\nPlease"), ALIASES)
    assert turn.replayed is False and turn.task_id is not None
    assert turn.message.role is MessageRole.STAFF and turn.message.seq == 1
    task = rig.tasks.get(OWNER, turn.task_id)
    assert task.conversation_id == c and task.subject_ref == "cust-1"
    assert task.tool_scope == [] and task.idempotency_key == f"turn:{turn.message.id}"
    assert task.title == "Reply: Where is my order? Please"
    steps = rig.tasks.steps(OWNER, task.id)
    assert [s.input for s in steps] == [
        {"model": {"model": "nano-model", "prompt": "Where is my order?\nPlease"}}
    ]
    assert rig.types(c) == [
        "conversation.created",
        "message.added",
        "turn.requested",
    ]
    requested = rig.repo.list_events(OWNER, conversation_id=c)[-1]
    assert (requested.message_id, requested.task_id) == (turn.message.id, task.id)


def test_the_task_follows_the_tier_of_the_current_version(rig: Rig) -> None:
    c = rig.conversation(rig.agent("boss"))
    turn = rig.turns.send_turn(OWNER, c, TurnCreate(content="hi"), ALIASES)
    assert turn.task_id is not None
    assert rig.tasks.steps(OWNER, turn.task_id)[0].input["model"]["model"] == "boss-model"


def test_a_replayed_turn_returns_the_same_message_and_task_and_no_second_event(rig: Rig) -> None:
    c = rig.conversation(rig.agent())
    body = TurnCreate(content="hello", idempotency_key="client-1")
    first = rig.turns.send_turn(OWNER, c, body, ALIASES)
    again = rig.turns.send_turn(OWNER, c, body, ALIASES)
    assert again.replayed is True and first.replayed is False
    assert (again.message, again.task_id) == (first.message, first.task_id)
    assert rig.types(c).count("turn.requested") == 1
    assert rig.types(c).count("message.added") == 1
    assert len(rig.tasks.list_tasks(OWNER)) == 1
    with pytest.raises(ConflictError):
        rig.turns.send_turn(
            OWNER, c, TurnCreate(content="different", idempotency_key="client-1"), ALIASES
        )


def test_a_replay_after_a_crash_between_message_and_task_still_gets_its_task(rig: Rig) -> None:
    c = rig.conversation(rig.agent())
    stored = rig.memory.add_message(OWNER, c, say("hello", idempotency_key="k"))  # the lost request
    turn = rig.turns.send_turn(
        OWNER, c, TurnCreate(content="hello", role="customer", idempotency_key="k"), ALIASES
    )
    assert turn.replayed and turn.message.id == stored.id and turn.task_id is not None
    assert rig.types(c).count("turn.requested") == 1


@pytest.mark.parametrize("why", ["no agent", "no aliases", "tier missing", "disabled", "gone"])
def test_a_turn_without_an_answerer_is_just_a_stored_message(rig: Rig, why: str) -> None:
    aliases: dict[str, str] | None = ALIASES
    agent: UUID | None = rig.agent()
    if why == "no agent":
        agent = None
    elif why == "no aliases":
        aliases = None
    elif why == "tier missing":
        aliases = {"boss": "b"}
    elif why == "disabled":
        agent = rig.agent(enabled=False)
    c = rig.conversation(agent)
    if why == "gone":
        rig.agents._rows.clear()
    turn = rig.turns.send_turn(OWNER, c, TurnCreate(content="hi"), aliases)
    assert turn.task_id is None and turn.message.seq == 1
    assert rig.types(c) == ["conversation.created", "message.added"]
    assert rig.tasks.list_tasks(OWNER) == []


def test_a_viewer_cannot_send_a_turn_and_a_foreign_conversation_is_not_found(rig: Rig) -> None:
    c = rig.conversation(rig.agent())
    with pytest.raises(PermissionDeniedError):
        rig.turns.send_turn(VIEWER, c, TurnCreate(content="hi"), ALIASES)
    with pytest.raises(PermissionDeniedError):
        rig.turns.events(VIEWER, c, 0, 10)
    with pytest.raises(TenantNotFoundError):
        rig.turns.send_turn(OWNER_B, c, TurnCreate(content="hi"), ALIASES)
    with pytest.raises(TenantNotFoundError):
        rig.turns.send_turn(OWNER, uuid4(), TurnCreate(content="hi"), ALIASES)
    assert (
        rig.turns.events(OWNER_B, None, 0, 10) == []
    )  # the other tenant's feed has nothing of ours


def test_a_huge_escaped_message_still_becomes_a_valid_deterministic_task(rig: Rig) -> None:
    c = rig.conversation(rig.agent())
    body = TurnCreate(content='"\n' * 8000, idempotency_key="big")
    first, again = (rig.turns.send_turn(OWNER, c, body, ALIASES) for _ in range(2))
    assert first.task_id is not None and first.task_id == again.task_id


# ---------------------------------------------------------------------------- the runner side


def _asked(rig: Rig) -> tuple[UUID, Any]:
    c = rig.conversation(rig.agent())
    turn = rig.turns.send_turn(OWNER, c, TurnCreate(content="hi"), ALIASES)
    assert turn.task_id is not None
    claimed = rig.tasks.claim(OWNER, "w1")  # the runner only records while it holds the claim
    assert claimed is not None and claimed.id == turn.task_id
    return c, claimed


def test_a_reply_is_stored_once_with_its_provenance_even_when_recorded_repeatedly(rig: Rig) -> None:
    c, task = _asked(rig)
    step = uuid4()
    for _ in range(3):
        rig.turns.record_reply(OWNER, task, step, "Your order shipped.")
    messages = rig.memory.messages(OWNER, c, 50, None)
    assert [m.role for m in messages] == [MessageRole.STAFF, MessageRole.AGENT]
    reply = messages[1]
    assert (reply.agent_id, reply.task_id, reply.step_id) == (task.agent_id, task.id, step)
    assert rig.types(c) == [
        "conversation.created",
        "message.added",
        "turn.requested",
        "message.added",
        "turn.replied",
    ]
    rig.turns.record_reply(
        OWNER, task, uuid4(), "A second step's answer"
    )  # another step: new reply
    assert len(rig.memory.messages(OWNER, c, 50, None)) == 3


def test_an_interrupted_reply_gets_its_missing_event_on_the_retry(rig: Rig) -> None:
    c, task = _asked(rig)
    step = uuid4()
    rig.memory.add_message(  # the message landed, the process died before turn.replied
        OWNER,
        c,
        MessageCreate(
            role=MessageRole.AGENT,
            content="answer",
            agent_id=task.agent_id,
            idempotency_key=f"reply:{task.id}:{step}",
        ),
        MessageSource(task_id=task.id, step_id=step),
    )
    rig.turns.record_reply(OWNER, task, step, "answer")
    rig.turns.record_reply(OWNER, task, step, "answer")
    assert rig.types(c).count("turn.replied") == 1
    assert len(rig.memory.messages(OWNER, c, 50, None)) == 2


def test_blank_oversized_and_conversationless_replies(rig: Rig) -> None:
    c, task = _asked(rig)
    rig.turns.record_reply(OWNER, task, uuid4(), "  \n ")
    assert len(rig.memory.messages(OWNER, c, 50, None)) == 1
    rig.turns.record_reply(OWNER, task, uuid4(), "x" * 20_000)
    assert len(rig.memory.messages(OWNER, c, 50, None)[-1].content) == 16_000
    plain = rig.tasks.create(OWNER, _task(rig, None))
    rig.turns.record_reply(OWNER, plain, uuid4(), "nobody is listening")
    rig.turns.record_failure(OWNER, plain, "model_error")
    assert rig.types().count("turn.replied") == 1 and rig.types().count("turn.failed") == 0


def _task(rig: Rig, conversation: UUID | None) -> Any:
    from app.tasks.models import TaskCreate

    return TaskCreate(title="t", agent_id=rig.agent(), conversation_id=conversation)


def test_a_reply_to_an_erased_conversation_is_dropped_not_retried_forever(rig: Rig) -> None:
    c, task = _asked(rig)
    rig.memory.delete_conversation(OWNER, c)
    rig.turns.record_reply(OWNER, task, uuid4(), "too late")  # does not raise
    rig.turns.record_failure(OWNER, task, "model_error")


def test_a_failure_is_recorded_once_per_task_and_code_with_no_content(rig: Rig) -> None:
    c, task = _asked(rig)
    for _ in range(2):
        rig.turns.record_failure(OWNER, task, "model_error")
    rig.turns.record_failure(OWNER, task, "timeout")
    failed = [e for e in rig.repo.list_events(OWNER, conversation_id=c) if e.type is T.TURN_FAILED]
    assert [(e.task_id, e.data) for e in failed] == [
        (task.id, {"code": "model_error"}),
        (task.id, {"code": "timeout"}),
    ]


def test_events_are_readable_by_a_manager_with_a_cursor(rig: Rig) -> None:
    c, _ = _asked(rig)
    everything = rig.turns.events(OWNER, c, 0, 100)
    assert [e.type for e in everything] == [T.CREATED, T.MESSAGE_ADDED, T.TURN_REQUESTED]
    assert rig.turns.events(OWNER, c, everything[0].seq, 100) == everything[1:]
    assert rig.turns.events(OWNER, None, 0, 100) == everything
    assert len(rig.turns.events(OWNER, c, 0, 1)) == 1


def test_a_dedupe_key_returns_the_existing_event_and_writes_no_second_row(rig: Rig) -> None:
    c = rig.conversation()
    first = rig.repo.append_event(OWNER, c, T.TURN_FAILED, data={"code": "x"}, dedupe_key="k-1")
    again = rig.repo.append_event(OWNER, c, T.TURN_FAILED, data={"code": "y"}, dedupe_key="k-1")
    other = rig.repo.append_event(OWNER, c, T.TURN_FAILED, dedupe_key="k-2")
    plain = [rig.repo.append_event(OWNER, c, T.TURN_FAILED) for _ in range(2)]  # no key: no dedupe
    assert first is not None and again == first and other is not None and other != first
    assert all(p is not None for p in plain) and rig.types(c).count("turn.failed") == 4
    assert rig.repo.append_event(OWNER, uuid4(), T.TURN_FAILED, dedupe_key="k-1") is None
    assert rig.repo.append_event(OWNER_B, c, T.TURN_FAILED, dedupe_key="k-9") is None


def test_a_reply_retried_with_other_text_keeps_the_first_reply_and_does_not_raise(rig: Rig) -> None:
    c, task = _asked(rig)
    step = uuid4()
    rig.turns.record_reply(OWNER, task, step, "first answer")
    rig.turns.record_reply(OWNER, task, step, "a different answer")  # the retry says something else
    replies = [m for m in rig.memory.messages(OWNER, c, 50, None) if m.role is MessageRole.AGENT]
    assert [m.content for m in replies] == ["first answer"]
    assert rig.types(c).count("turn.replied") == 1


def test_a_failure_code_outside_the_key_alphabet_still_dedupes(rig: Rig) -> None:
    c, task = _asked(rig)
    for _ in range(2):
        rig.turns.record_failure(OWNER, task, "weird code/with spaces")
    assert rig.types(c).count("turn.failed") == 1


# ---------------------------------------------------------------------------- claim fence


def test_a_reply_from_a_worker_that_lost_the_claim_is_refused_and_writes_nothing(rig: Rig) -> None:
    c, task = _asked(rig)
    before = rig.types(c)
    for lost in (
        task.model_copy(update={"claimed_by": "w2"}),
        task.model_copy(update={"attempts": 9}),
    ):
        with pytest.raises(StaleClaimError):
            rig.turns.record_reply(OWNER, lost, uuid4(), "late answer")
    assert rig.types(c) == before and len(rig.memory.messages(OWNER, c, 50, None)) == 1
    rig.tasks.cancel(OWNER, task.id, TaskCancel())  # the claim ends with the task
    with pytest.raises(StaleClaimError):
        rig.turns.record_reply(OWNER, task, uuid4(), "after cancel")


def test_a_reply_needs_a_claimed_task_and_the_error_is_a_plain_conflict(rig: Rig) -> None:
    c = rig.conversation(rig.agent())
    task_id = rig.turns.send_turn(OWNER, c, TurnCreate(content="hi"), ALIASES).task_id
    assert task_id is not None
    queued = rig.tasks.get(OWNER, task_id)
    assert queued.claimed_by is None
    with pytest.raises(ConflictError) as raised:
        rig.turns.record_reply(OWNER, queued, uuid4(), "answer")
    assert type(raised.value) is ConflictError


def test_the_fence_also_guards_the_event_append(rig: Rig) -> None:
    c, task = _asked(rig)
    fence = ClaimFence(task_id=task.id, worker="w2", attempt=task.attempts)
    with pytest.raises(StaleClaimError):
        rig.repo.append_event(OWNER, c, T.TURN_REPLIED, task_id=task.id, fence=fence)
    ok = ClaimFence(task_id=task.id, worker="w1", attempt=task.attempts)
    assert rig.repo.append_event(OWNER, c, T.TURN_REPLIED, task_id=task.id, fence=ok) is not None


def test_a_replayed_reply_is_returned_as_stored_whatever_the_retry_said(rig: Rig) -> None:
    c, task = _asked(rig)
    step = uuid4()
    source = MessageSource(task_id=task.id, step_id=step)
    key = f"reply:{task.id}:{step}"
    first = rig.repo.add_message_ex(
        OWNER, c, MessageCreate(role=MessageRole.AGENT, content="one", idempotency_key=key), source
    )
    again = rig.repo.add_message_ex(
        OWNER, c, MessageCreate(role=MessageRole.AGENT, content="two", idempotency_key=key), source
    )
    assert first is not None and again == (first[0], False)
    # a client-supplied key still must repeat the same message
    rig.repo.add_message_ex(OWNER, c, say("a", idempotency_key="cl-1"))
    with pytest.raises(ConflictError):
        rig.repo.add_message_ex(OWNER, c, say("b", idempotency_key="cl-1"))


def test_a_retried_reply_with_other_text_still_gets_its_missing_event(rig: Rig) -> None:
    c, task = _asked(rig)
    step = uuid4()
    rig.memory.add_message(  # the first call stored the message and died before turn.replied
        OWNER,
        c,
        MessageCreate(
            role=MessageRole.AGENT,
            content="first",
            agent_id=task.agent_id,
            idempotency_key=f"reply:{task.id}:{step}",
        ),
        MessageSource(task_id=task.id, step_id=step),
    )
    rig.turns.record_reply(OWNER, task, step, "second try, other words")
    rig.turns.record_reply(OWNER, task, step, "third try")
    assert rig.types(c).count("turn.replied") == 1
    assert [
        m.content for m in rig.memory.messages(OWNER, c, 50, None) if m.role is MessageRole.AGENT
    ] == ["first"]


# ---------------------------------------------------------------------------- replay and the agent


def test_a_replayed_turn_keeps_its_task_when_the_agent_changed_meanwhile(rig: Rig) -> None:
    agent = rig.agent("nano")
    c = rig.conversation(agent)
    body = TurnCreate(content="hello", idempotency_key="client-1")
    first = rig.turns.send_turn(OWNER, c, body, ALIASES)
    again = rig.turns.send_turn(OWNER, c, body, {"nano": "another-model"})  # the alias changed
    AgentService(rig.agents).update(OWNER, agent, AgentUpdate(enabled=False))  # and it was disabled
    last = rig.turns.send_turn(OWNER, c, body, ALIASES)
    assert first.task_id is not None and again.task_id == first.task_id == last.task_id
    assert again.replayed and last.replayed
    assert rig.types(c).count("turn.requested") == 1 and len(rig.tasks.list_tasks(OWNER)) == 1
