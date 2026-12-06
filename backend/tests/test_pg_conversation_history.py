# ruff: noqa: E501, F811
"""Conversation history and summaries on a REAL PostgreSQL 17 (disposable local cluster; skipped unless NEXORO_IT_PG_BIN
is set): messages come back in order and page backwards, a summary is stored with its citations and regenerated with a
new revision, and another workspace can read or write neither. The turn path itself is in ``test_pg_conversations``."""

from typing import Any

import pytest

from app.core.security.contracts import TenantNotFoundError
from app.memory.models import ConversationCreate, MessageCreate, MessageRole, SummaryCreate
from app.skills.errors import InvalidReferenceError
from tests.pg_support import principal_of
from tests.test_pg_integration import Stack, fresh_cluster, pg_cluster, stack  # noqa: F401

pytestmark = pytest.mark.pgreal


def talk(stack: Stack, who: Any, count: int = 5) -> tuple[Any, list[Any]]:
    made = stack.memory.create_conversation(who, ConversationCreate())
    sent = [
        stack.memory.add_message(
            who, made.id, MessageCreate(role=MessageRole.CUSTOMER, content=f"message {n}")
        )
        for n in range(count)
    ]
    return made, sent


def test_history_comes_back_in_order_and_pages_backwards(stack: Stack) -> None:
    who = principal_of(stack.member())
    made, sent = talk(stack, who)
    everything = stack.memory.messages(who, made.id, 50, None)
    assert [m.content for m in everything] == [f"message {n}" for n in range(5)]
    assert [m.seq for m in everything] == sorted(m.seq for m in everything)
    last_two = stack.memory.messages(who, made.id, 2, None)
    assert [m.content for m in last_two] == ["message 3", "message 4"]
    earlier = stack.memory.messages(who, made.id, 2, last_two[0].seq)
    assert [m.content for m in earlier] == ["message 1", "message 2"]
    assert [c.id for c in stack.memory.list_conversations(who, None, 10)] == [made.id]


def test_a_summary_is_stored_with_its_citations_and_regenerated_with_a_new_revision(
    stack: Stack,
) -> None:
    who = principal_of(stack.member())
    made, sent = talk(stack, who, 3)
    ids = [m.id for m in sent]
    first = stack.memory.put_summary(
        who, made.id, SummaryCreate(content="Three greetings.", source_message_ids=ids)
    )
    assert (
        first.revision == 1
        and first.content == "Three greetings."
        and set(first.source_message_ids) == set(ids)
    )
    second = stack.memory.put_summary(
        who, made.id, SummaryCreate(content="Greetings, revised.", source_message_ids=ids[:2])
    )
    assert second.revision == first.revision + 1
    got = stack.memory.get_summary(who, made.id)
    assert (got.content, got.revision) == ("Greetings, revised.", second.revision) and set(got.source_message_ids) == set(ids[:2])  # fmt: skip


def test_a_summary_cannot_cite_a_message_from_another_conversation_or_workspace(
    stack: Stack,
) -> None:
    a, b = stack.member(), stack.member()
    pa, pb = principal_of(a), principal_of(b)
    mine, mine_msgs = talk(stack, pa, 1)
    other, other_msgs = talk(stack, pb, 1)
    with pytest.raises(InvalidReferenceError):
        stack.memory.put_summary(
            pa, mine.id, SummaryCreate(content="x", source_message_ids=[other_msgs[0].id])
        )
    with pytest.raises(TenantNotFoundError):
        stack.memory.get_summary(pa, mine.id)  # none written


def test_another_workspace_cannot_read_or_write_history_or_summary(stack: Stack) -> None:
    a, b = stack.member(), stack.member()
    pa, pb = principal_of(a), principal_of(b)
    made, sent = talk(stack, pa, 2)
    stack.memory.put_summary(
        pa, made.id, SummaryCreate(content="Private.", source_message_ids=[sent[0].id])
    )
    for call in (
        lambda: stack.memory.messages(pb, made.id, 50, None),
        lambda: stack.memory.get_summary(pb, made.id),
        lambda: stack.memory.put_summary(
            pb, made.id, SummaryCreate(content="x", source_message_ids=[sent[0].id])
        ),
        lambda: stack.memory.add_message(
            pb, made.id, MessageCreate(role=MessageRole.CUSTOMER, content="intrusion")
        ),
        lambda: stack.memory.get_conversation(pb, made.id),
    ):
        with pytest.raises(TenantNotFoundError):
            call()
    assert stack.memory.list_conversations(pb, None, 10) == []
    assert len(stack.memory.messages(pa, made.id, 50, None)) == 2
