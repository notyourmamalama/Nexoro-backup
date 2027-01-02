# ruff: noqa: F811
"""The list of chats, their names and deleting one, on a REAL PostgreSQL 17 (S9-T04; skipped
unless NEXORO_IT_PG_BIN is set)."""

from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError
from app.files.postgres import PostgresFileRepository
from app.files.service import FileService
from app.files.storage import LocalFileStorage, StorageError
from app.files.validate import UploadRefusedError
from app.memory.models import ConversationCreate, MessageCreate, MessageRole
from app.skills.errors import ConflictError
from app.tasks.models import TaskCancel
from tests.pg_support import principal_of
from tests.test_pg_integration import Stack, fresh_cluster, pg_cluster, stack  # noqa: F401

pytestmark = pytest.mark.pgreal


def chat(stack: Stack, who: Any, title: str | None, *texts: str) -> UUID:
    made = stack.memory.create_conversation(who, ConversationCreate(title=title))
    for text in texts:
        stack.memory.add_message(who, made.id, MessageCreate(role=MessageRole.STAFF, content=text))
    return made.id


def run(stack: Stack, sql: str, *params: Any) -> None:
    with stack.cluster.admin() as connection:
        connection.execute(sql, params)


def names(stack: Stack, who: Any, **how: Any) -> list[str | None]:
    return [c.title for c in stack.memory.list_conversations(who, None, 50, **how)]


def test_the_list_is_by_last_use_in_pages_and_finds_names_and_messages(stack: Stack) -> None:
    who, other = principal_of(stack.member()), principal_of(stack.member())
    first = chat(stack, who, "Prices 50%", "hello")
    chat(stack, who, "Hours", "When do you open on Sunday?")
    chat(stack, who, "Empty")
    chat(stack, other, "Prices elsewhere", "Sunday")
    assert names(stack, who) == ["Hours", "Prices 50%"]
    chat_again = MessageCreate(role=MessageRole.STAFF, content="again")
    stack.memory.add_message(who, first, chat_again)
    assert names(stack, who) == ["Prices 50%", "Hours"]

    assert names(stack, who, search="ICES") == ["Prices 50%"]
    assert names(stack, who, search="sunday") == ["Hours"]
    assert names(stack, who, search="0%") == ["Prices 50%"]  # not a pattern
    assert names(stack, who, search="%") == ["Prices 50%"]
    assert names(stack, who, search="""' " ) :* & !""") == []

    # many chats used at the same moment: no gap and no double between the pages
    for n in range(5):
        chat(stack, who, f"More {n}", "x")
    run(stack, "UPDATE nexoro.conversations SET last_message_at = now()"
        " WHERE tenant_id = %s AND title LIKE 'More%%'", who.tenant.tenant_id)  # fmt: skip
    everything = [c.id for c in stack.memory.list_conversations(who, None, 50)]
    paged: list[UUID] = []
    before = None
    while page := stack.memory.list_conversations(who, None, 2, before=before):
        paged += [c.id for c in page]
        assert page[-1].last_message_at is not None
        before = (page[-1].last_message_at, page[-1].id)
    assert paged == everything and len(set(paged)) == 7


def test_a_chat_without_a_name_gets_one_and_a_given_name_stays(stack: Stack) -> None:
    who, other = principal_of(stack.member()), principal_of(stack.member())
    unnamed = chat(stack, who, None, "How much is a haircut?\nThanks")
    stack.memory.name_from_message(who, unnamed, "How much is a haircut?\nThanks")
    stack.memory.name_from_message(who, unnamed, "Something later")
    assert names(stack, who) == ["How much is a haircut?"]
    assert stack.memory.rename_conversation(who, unnamed, "Haircuts").title == "Haircuts"
    stack.memory.name_from_message(who, unnamed, "Something later")
    assert names(stack, who) == ["Haircuts"]
    with pytest.raises(TenantNotFoundError):
        stack.memory.rename_conversation(other, unnamed, "Mine now")
    stack.memory.name_from_message(other, unnamed, "Mine now")
    assert names(stack, who) == ["Haircuts"]


def test_deleting_takes_the_stored_files_and_keeps_the_tasks(stack: Stack, tmp_path: Path) -> None:
    member = stack.member()
    who = principal_of(member)
    storage = LocalFileStorage(tmp_path)
    files = FileService(PostgresFileRepository(stack.engine, stack.signer), storage, stack.memory)
    cid, kept = chat(stack, who, "Delete me"), chat(stack, who, "Keep me", "x")
    sent = files.upload(who, cid, "a.txt", "text/plain", b"some text")
    never_sent = files.upload(who, cid, "b.txt", "text/plain", b"other text")
    other = files.upload(who, kept, "c.txt", "text/plain", b"third text")
    message = MessageCreate(role=MessageRole.STAFF, content="see the file")
    stored, _ = stack.memory.add_message_ex(who, cid, message)
    run(stack, "UPDATE nexoro.files SET message_id = %s WHERE id = %s", stored.id, sent.id)
    task = stack.task(member, stack.agent(member), steps=({"kind": "noop"},))
    run(stack, "UPDATE nexoro.tasks SET conversation_id = %s WHERE id = %s", cid, task.id)

    with pytest.raises(ConflictError):  # an agent is not done with it
        stack.memory.delete_conversation(who, cid, files.eraser(who, cid))
    assert storage.exists(sent.storage_key)
    # the chat's own task is done, and a part of it that another agent got is not
    part = stack.task(member, stack.agent(member), steps=({"kind": "noop"},))
    run(
        stack,
        "UPDATE nexoro.tasks SET parent_task_id = %s, depth = 1, origin = 'delegation', "
        "delegated_by_agent_id = agent_id WHERE id = %s",
        task.id,
        part.id,
    )
    run(
        stack,
        "UPDATE nexoro.tasks SET status = 'completed', completed_at = now() WHERE id = %s",
        task.id,
    )
    with pytest.raises(ConflictError):
        stack.memory.delete_conversation(who, cid, files.eraser(who, cid))
    stack.tasks.cancel(who, part.id, TaskCancel())

    def refuse(key: str) -> None:
        raise StorageError("disk")

    delete, storage.delete = storage.delete, refuse  # type: ignore[method-assign]
    with pytest.raises(UploadRefusedError):
        stack.memory.delete_conversation(who, cid, files.eraser(who, cid))
    assert stack.memory.get_conversation(who, cid).title == "Delete me"
    storage.delete = delete  # type: ignore[method-assign]

    stack.memory.delete_conversation(who, cid, files.eraser(who, cid))
    assert not storage.exists(sent.storage_key) and not storage.exists(never_sent.storage_key)
    assert storage.exists(other.storage_key) and names(stack, who) == ["Keep me"]
    assert stack.tasks.get(who, task.id).conversation_id is None
    with pytest.raises(TenantNotFoundError):
        stack.memory.delete_conversation(who, cid, files.eraser(who, cid))


def test_a_member_and_another_workspace_cannot_delete(stack: Stack) -> None:
    owner = stack.member()
    cid = chat(stack, principal_of(owner), "Mine", "x")
    with pytest.raises(PermissionDeniedError):
        stack.memory.delete_conversation(principal_of(stack.member(owner.tenant, "member")), cid)
    with pytest.raises(TenantNotFoundError):
        stack.memory.delete_conversation(principal_of(stack.member()), cid)
    assert names(stack, principal_of(owner)) == ["Mine"]
