# ruff: noqa: E501, F811
"""Knowledge sources and search on a REAL PostgreSQL 17 (disposable local cluster; skipped unless NEXORO_IT_PG_BIN is
set): a document is added, extracted into proposals with verbatim evidence, searched, approved by a person into a
verified memory, and everything stays inside its own workspace. Production service and repositories; the rule-based
extractor needs no model, so nothing here touches a provider."""

import pytest

from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError
from app.knowledge.extractors import RuleExtractor
from app.knowledge.models import ExtractionStatus, ProposalStatus, SourceStatus
from app.knowledge.postgres import PostgresKnowledgeRepository
from app.knowledge.service import KnowledgeService
from app.memory.models import MemoryCategory, MemoryStatus, SourceKind, Verification
from app.skills.errors import ConflictError
from tests.pg_support import principal_of, scalar
from tests.test_pg_integration import Stack, fresh_cluster, pg_cluster, stack  # noqa: F401

pytestmark = pytest.mark.pgreal

HOURS = "Opening hours: Monday to Friday 9am to 5pm"
DOC = f"Company handbook\n{HOURS}\nSupport email: help@example.com\nWe are based in Berlin.\n".encode()


def service(stack: Stack) -> KnowledgeService:
    repo = PostgresKnowledgeRepository(stack.engine, stack.signer)
    return KnowledgeService(repo, stack.memory, stack.memory_repo, (RuleExtractor(),))


def test_a_document_is_added_extracted_searched_and_its_proposals_carry_evidence(
    stack: Stack,
) -> None:
    who = principal_of(stack.member())
    knowledge = service(stack)
    source, created = knowledge.ingest(
        who, filename="handbook.txt", media_type="text/plain", data=DOC
    )
    assert created and (source.status, source.extraction_status) == (
        SourceStatus.READY,
        ExtractionStatus.DONE,
    )
    assert source.section_count >= 1 and source.size_bytes == len(DOC) and len(source.sha256) == 64
    assert knowledge.content(who, source.id)[1] == DOC  # the original is kept
    again, created_again = knowledge.ingest(
        who, filename="copy.txt", media_type="text/plain", data=DOC
    )
    assert not created_again and again.id == source.id  # the same content is the same source
    found = knowledge.search(who, "Berlin")
    assert (
        found
        and all(s.id == source.id for _, s in found)
        and any("Berlin" in sec.text for sec, _ in found)
    )
    [pending] = [
        p for p in knowledge.proposals(who, source_id=source.id) if p.fact_key == "opening_hours"
    ]
    assert (pending.status, pending.extractor) == (ProposalStatus.PENDING, "rules.v1")
    [section] = [s for s in knowledge.sections(who, source.id) if HOURS in s.text]
    assert (
        section.text[pending.evidence.start : pending.evidence.end]
        == pending.evidence.quote
        == HOURS
    )
    assert scalar(stack.cluster, "SELECT count(*) FROM nexoro.memories WHERE tenant_id = %s", [who.tenant.tenant_id]) == 0  # a proposal is not a fact  # fmt: skip


def test_approval_by_a_person_makes_a_verified_memory_and_a_decision_is_final(stack: Stack) -> None:
    who = principal_of(stack.member())
    knowledge = service(stack)
    source, _ = knowledge.ingest(who, filename="handbook.txt", media_type="text/plain", data=DOC)
    pending = next(
        p for p in knowledge.proposals(who, source_id=source.id) if p.fact_key == "opening_hours"
    )
    approved = knowledge.approve(who, pending.id)
    assert approved.status is ProposalStatus.APPROVED and approved.memory_id is not None
    memory = stack.memory.get_memory(who, approved.memory_id)
    assert (memory.verification, memory.source_kind, memory.status, memory.content) == (Verification.VERIFIED, SourceKind.IMPORTED, MemoryStatus.ACTIVE, HOURS)  # fmt: skip
    assert memory.category is MemoryCategory.BUSINESS and memory.source_ref == f"knowledge:{source.id}:v1#{pending.evidence.section_id}"  # fmt: skip
    with pytest.raises(ConflictError):
        knowledge.approve(who, pending.id)
    with pytest.raises(ConflictError):  # the decision names the note: it is stopped, not deleted
        stack.memory.delete_memory(who, memory.id)
    with pytest.raises(ConflictError):
        knowledge.reject(who, pending.id)


def test_removing_a_document_purges_its_content_and_search_hits(stack: Stack) -> None:
    who = principal_of(stack.member())
    knowledge = service(stack)
    source, _ = knowledge.ingest(who, filename="handbook.txt", media_type="text/plain", data=DOC)
    assert knowledge.search(who, "Berlin")
    knowledge.remove(who, source.id)
    assert knowledge.search(who, "Berlin") == []
    assert scalar(stack.cluster, "SELECT count(*) FROM nexoro.knowledge_sections WHERE source_id = %s", [source.id]) == 0  # fmt: skip


def test_an_unreadable_document_is_recorded_as_failed_with_a_fixed_code(stack: Stack) -> None:
    who = principal_of(stack.member())
    source, _ = service(stack).ingest(who, filename="bad.docx", media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document", data=b"not a zip")  # fmt: skip
    assert source.status is SourceStatus.FAILED and source.section_count == 0


def test_another_workspace_sees_and_changes_nothing_and_a_viewer_is_refused(stack: Stack) -> None:
    owner, other = stack.member(), stack.member()
    po, pb = principal_of(owner), principal_of(other)
    knowledge = service(stack)
    source, _ = knowledge.ingest(po, filename="handbook.txt", media_type="text/plain", data=DOC)
    proposal = knowledge.proposals(po, source_id=source.id)[0]
    for call in (
        lambda: knowledge.get(pb, source.id),
        lambda: knowledge.content(pb, source.id),
        lambda: knowledge.sections(pb, source.id),
        lambda: knowledge.remove(pb, source.id),
        lambda: knowledge.proposal(pb, proposal.id),
        lambda: knowledge.approve(pb, proposal.id),
        lambda: knowledge.reject(pb, proposal.id),
    ):
        with pytest.raises(TenantNotFoundError):
            call()
    assert (
        knowledge.list_sources(pb) == []
        and knowledge.search(pb, "Berlin") == []
        and knowledge.proposals(pb) == []
    )
    theirs, created = knowledge.ingest(
        pb, filename="handbook.txt", media_type="text/plain", data=DOC
    )
    assert created and theirs.id != source.id  # identical content elsewhere is its own source
    assert knowledge.get(po, source.id).status is SourceStatus.READY  # untouched
    viewer = principal_of(stack.member(owner.tenant, "viewer"))
    with pytest.raises(PermissionDeniedError):
        knowledge.ingest(viewer, filename="x.txt", media_type="text/plain", data=b"Hello")
