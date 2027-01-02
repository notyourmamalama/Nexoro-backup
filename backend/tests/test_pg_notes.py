# ruff: noqa: F811
"""Finding notes and paging through them on a REAL PostgreSQL 17 (S9-T06; skipped unless
NEXORO_IT_PG_BIN is set)."""

from typing import Any
from uuid import UUID

import pytest

from app.memory.models import Memory, MemoryCategory, MemoryCreate, MemoryStatus, SourceKind
from tests.pg_support import principal_of
from tests.test_pg_integration import Stack, fresh_cluster, pg_cluster, stack  # noqa: F401

pytestmark = pytest.mark.pgreal


def note(stack: Stack, who: Any, text: str) -> Memory:
    return stack.memory.create_memory(
        who,
        MemoryCreate(
            category=MemoryCategory.BUSINESS, content=text, source_kind=SourceKind.USER_STATED
        ),
    )


def notes(stack: Stack, who: Any, limit: int = 50, **how: Any) -> list[Memory]:
    how.setdefault("status", MemoryStatus.ACTIVE)
    return stack.memory.list_memories(
        who, category=None, subject_ref=None, include_expired=False, limit=limit, **how
    )


def test_notes_are_found_paged_and_kept_apart(stack: Stack) -> None:
    who, other = principal_of(stack.member()), principal_of(stack.member())
    haircut = note(stack, who, "Haircut costs 40 EUR, 50% for children")
    note(stack, who, "Closed on 24 December")
    note(stack, other, "Haircut elsewhere")

    def found(words: str, **how: Any) -> list[str]:
        return [m.content for m in notes(stack, who, search=words, **how)]

    assert found("AIRCU") == [haircut.content]
    assert found("december closed") == ["Closed on 24 December"]
    assert found("0%") == [haircut.content]  # not a pattern
    assert found("""' " ) :* & !""") == []
    stack.memory.archive_memory(who, haircut.id)
    assert found("haircut") == []
    assert found("haircut", status=MemoryStatus.ARCHIVED) == [haircut.content]

    # many notes of the same moment: no gap and no double between the pages
    for n in range(5):
        note(stack, who, f"More {n}")
    with stack.cluster.admin() as connection:
        connection.execute(
            "UPDATE nexoro.memories SET created_at = now() WHERE tenant_id = %s"
            " AND content LIKE 'More%%'",
            (who.tenant.tenant_id,),
        )
    everything = [m.id for m in notes(stack, who)]
    paged: list[UUID] = []
    before = None
    while page := notes(stack, who, 2, before=before):
        paged += [m.id for m in page]
        before = (page[-1].created_at, page[-1].id)
    assert paged == everything and len(set(paged)) == 6
