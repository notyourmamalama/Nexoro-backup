# ruff: noqa: E501, F811
"""Memory records on a REAL PostgreSQL 17 (disposable local cluster; skipped unless NEXORO_IT_PG_BIN is set): store,
read back, search, correct, archive and delete a tenant's memory through the production service and repository, and
prove another workspace never sees it (the database's own row-level security, not only the service)."""

import pytest

from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError
from app.memory.models import (
    MemoryCategory,
    MemoryCorrect,
    MemoryCreate,
    MemoryStatus,
    SourceKind,
    Verification,
)
from app.skills.errors import ConflictError
from tests.pg_support import principal_of, scalar
from tests.test_pg_integration import Stack, fresh_cluster, pg_cluster, stack  # noqa: F401

pytestmark = pytest.mark.pgreal

HOURS = "We open at nine."


def business(content: str = HOURS, key: str | None = "hours") -> MemoryCreate:
    return MemoryCreate(category=MemoryCategory.BUSINESS, fact_key=key, content=content, source_kind=SourceKind.USER_STATED)  # fmt: skip


def test_a_memory_is_stored_read_back_listed_and_archived(stack: Stack) -> None:
    me = stack.member()
    who = principal_of(me)
    made = stack.memory.create_memory(who, business())
    assert (made.tenant_id, made.status, made.verification) == (me.tenant, MemoryStatus.ACTIVE, Verification.VERIFIED)  # fmt: skip
    assert stack.memory.get_memory(who, made.id).content == HOURS
    listed = stack.memory.list_memories(who, category=MemoryCategory.BUSINESS, subject_ref=None, status=None, include_expired=False, limit=50)  # fmt: skip
    assert [m.id for m in listed] == [made.id]
    archived = stack.memory.archive_memory(who, made.id)
    assert archived.status is MemoryStatus.ARCHIVED and archived.archived_at is not None
    assert stack.memory.list_memories(who, category=MemoryCategory.BUSINESS, subject_ref=None, status=MemoryStatus.ACTIVE, include_expired=False, limit=50) == []  # fmt: skip
    assert (
        stack.memory.get_memory(who, made.id).status is MemoryStatus.ARCHIVED
    )  # kept, not deleted
    with pytest.raises(ConflictError):
        stack.memory.archive_memory(who, made.id)  # already archived


def test_a_correction_archives_the_old_record_and_links_the_new_one(stack: Stack) -> None:
    who = principal_of(stack.member())
    old = stack.memory.create_memory(who, business())
    new = stack.memory.correct_memory(who, old.id, MemoryCorrect(content="We open at ten.", source_kind=SourceKind.USER_STATED))  # fmt: skip
    assert (
        new.supersedes == old.id
        and new.content == "We open at ten."
        and new.status is MemoryStatus.ACTIVE
    )
    assert stack.memory.get_memory(who, old.id).status is MemoryStatus.ARCHIVED


def test_a_customer_memory_is_kept_per_subject_and_a_second_verified_fact_conflicts(
    stack: Stack,
) -> None:
    who = principal_of(stack.member())
    mine = MemoryCreate(category=MemoryCategory.CUSTOMER, subject_ref="cust-1", fact_key="plan", content="Pro plan", source_kind=SourceKind.USER_STATED)  # fmt: skip
    stack.memory.create_memory(who, mine)
    with pytest.raises(ConflictError):
        stack.memory.create_memory(
            who, mine.model_copy(update={"content": "Free plan"})
        )  # explicit correction needed
    other = stack.memory.list_memories(who, category=MemoryCategory.CUSTOMER, subject_ref="cust-2", status=None, include_expired=False, limit=50)  # fmt: skip
    assert other == []


def test_another_workspace_never_sees_reads_or_changes_the_memory(stack: Stack) -> None:
    a, b = stack.member(), stack.member()
    pa, pb = principal_of(a), principal_of(b)
    made = stack.memory.create_memory(pa, business("Secret price list"))
    assert stack.memory.list_memories(pb, category=MemoryCategory.BUSINESS, subject_ref=None, status=None, include_expired=False, limit=50) == []  # fmt: skip
    with pytest.raises(TenantNotFoundError):
        stack.memory.get_memory(pb, made.id)
    with pytest.raises(TenantNotFoundError):
        stack.memory.archive_memory(pb, made.id)
    with pytest.raises(TenantNotFoundError):
        stack.memory.delete_memory(pb, made.id)
    assert stack.memory.get_memory(pa, made.id).status is MemoryStatus.ACTIVE  # untouched
    assert scalar(stack.cluster, "SELECT count(*) FROM nexoro.memories WHERE id = %s", [made.id]) == 1  # fmt: skip


def test_a_viewer_reads_business_memory_but_cannot_write_and_only_an_owner_deletes(
    stack: Stack,
) -> None:
    owner = stack.member()
    viewer = stack.member(owner.tenant, "viewer")
    po, pv = principal_of(owner), principal_of(viewer)
    made = stack.memory.create_memory(po, business())
    assert stack.memory.get_memory(pv, made.id).id == made.id
    with pytest.raises(PermissionDeniedError):
        stack.memory.create_memory(pv, business("x", key="other"))
    with pytest.raises(PermissionDeniedError):
        stack.memory.archive_memory(pv, made.id)
    with pytest.raises(PermissionDeniedError):
        stack.memory.delete_memory(pv, made.id)
    stack.memory.delete_memory(po, made.id)
    with pytest.raises(TenantNotFoundError):
        stack.memory.get_memory(po, made.id)
