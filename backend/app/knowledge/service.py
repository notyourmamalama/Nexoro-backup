# ruff: noqa: E501 - long guarded conditions and constructors
"""Knowledge ingestion, extraction and human verification for an authorized tenant principal.

Owners and members work with knowledge (viewers get 403; a missing record and another tenant's
record are the same 404). The pipeline, in order:

1. INGEST: validate type and size, extract text (``app.knowledge.text``), store the original bytes,
   the sections and the metadata. A document that cannot be read is recorded as failed with a fixed
   code and stores nothing else. The same content (hash) is stored once per tenant.
2. EXTRACT: a ``FactExtractor`` turns sections into schema-validated PROPOSALS with verbatim
   evidence. Provider failures are recorded as fixed codes and leave the sources intact. Each
   proposal is checked against the existing memory system for duplicates and conflicts.
3. VERIFY: a person approves or rejects. Approval creates the fact in the EXISTING memory system
   as ``imported`` (verified) with a source reference back to the document and section; a proposal
   that would replace a verified fact needs that fact named explicitly (``replaces``), exactly like
   any other correction, so an extraction can never overwrite verified information on its own.

Document content is data. Nothing here interprets, executes or follows it.
"""

import hashlib
import re
from collections.abc import Sequence
from uuid import UUID

from app import telemetry
from app.agents.service import MANAGE_ROLES
from app.core.security.contracts import (
    PermissionDeniedError,
    TenantNotFoundError,
    TenantPrincipal,
    TenantRole,
)
from app.knowledge.extractors import ExtractionError, ExtractionResult, FactExtractor, ProposedFact
from app.knowledge.models import (
    TEXT_TYPE,
    Conflict,
    Evidence,
    ExtractionStatus,
    Proposal,
    ProposalOut,
    ProposalStatus,
    Section,
    Source,
    SourceStatus,
    TextCreate,
    TextReplace,
)
from app.knowledge.repository import KnowledgeRepository, NewProposal, NewSource
from app.knowledge.text import IngestError, extract_sections
from app.memory.models import MemoryCreate, SourceKind
from app.memory.repository import MemoryRepository
from app.memory.service import MemoryService
from app.skills.errors import ConflictError, InvalidReferenceError

SECTION_PAGE = 500


def proposal_out(proposal: Proposal) -> ProposalOut:
    return ProposalOut.model_validate(proposal.model_dump(exclude={"tenant_id"}))


def _text_name(title: str) -> str:
    return (re.sub(r"[^\w .-]", "_", title).strip()[:100] or "text") + ".txt"


def _same(a: str, b: str) -> bool:
    return " ".join(a.split()).casefold() == " ".join(b.split()).casefold()


class KnowledgeService:
    def __init__(
        self,
        repository: KnowledgeRepository,
        memory: MemoryService,
        memory_repository: MemoryRepository,
        extractors: Sequence[FactExtractor],
    ) -> None:
        self._repo = repository
        self._memory = memory
        self._memories = memory_repository
        self._extractors = {e.name: e for e in extractors}
        self._default = extractors[0].name if extractors else None

    # ------------------------------------------------------------------ checks

    @staticmethod
    def _require_manage(principal: TenantPrincipal) -> None:
        if principal.tenant.role not in MANAGE_ROLES:
            raise PermissionDeniedError

    def _source(self, principal: TenantPrincipal, source_id: UUID) -> Source:
        found = self._repo.get_source(principal, source_id)
        if found is None:
            raise TenantNotFoundError
        return found

    @staticmethod
    def _require_owner_or_uploader(principal: TenantPrincipal, source: Source) -> None:
        if principal.tenant.role is not TenantRole.OWNER and source.created_by != principal.user_id:
            raise PermissionDeniedError

    # ------------------------------------------------------------------ ingestion

    def ingest(
        self,
        principal: TenantPrincipal,
        *,
        filename: str,
        media_type: str,
        data: bytes,
        title: str | None = None,
        extract: bool = True,
    ) -> tuple[Source, bool]:
        """The source and whether this call created it. An unreadable document is stored as failed
        (metadata and a fixed code only); the same content twice is the same source."""
        self._require_manage(principal)
        digest = hashlib.sha256(data).hexdigest()
        new = NewSource(
            (title or filename)[:200] or "document", filename[:200], media_type, len(data), digest
        )
        existing = self._repo.find_by_hash(principal, digest)
        if existing is not None:
            return existing, False
        try:
            sections = extract_sections(filename, media_type, data)
        except IngestError as error:
            telemetry.count("nexoro.knowledge.ingest", outcome="failed", error_code=error.code)
            return self._repo.insert_source(principal, new, None, [], error.code), True
        try:
            source = self._repo.insert_source(principal, new, data, sections, None)
        except ConflictError:  # a parallel ingestion of the same content won
            raced = self._repo.find_by_hash(principal, digest)
            if raced is None:
                raise
            return raced, False
        telemetry.count("nexoro.knowledge.ingest", outcome="ready")
        if extract and self._default is not None:
            self.extract(principal, source.id)
        return self._source(principal, source.id), True

    def replace(
        self,
        principal: TenantPrincipal,
        source_id: UUID,
        *,
        filename: str,
        media_type: str,
        data: bytes,
        title: str | None = None,
        version: int | None = None,
    ) -> Source:
        """A new version of the document: new sections, older pending proposals superseded (facts
        already approved stay, with their provenance pointing at the version they came from)."""
        self._require_manage(principal)
        source = self._source(principal, source_id)
        self._require_owner_or_uploader(principal, source)
        try:
            sections = extract_sections(filename, media_type, data)
        except IngestError:
            raise InvalidReferenceError from None  # the old version stays untouched
        new = NewSource(
            (title or source.title),
            filename[:200],
            media_type,
            len(data),
            hashlib.sha256(data).hexdigest(),
        )
        replaced = self._repo.replace_content(
            principal, source_id, version or source.version, new, data, sections
        )
        if replaced is None:
            raise ConflictError  # removed, failed, or changed by someone else meanwhile
        return replaced

    def add_text(self, principal: TenantPrincipal, data: TextCreate) -> tuple[Source, bool]:
        return self.ingest(
            principal,
            filename=_text_name(data.title),
            media_type=TEXT_TYPE,
            data=data.text.encode(),
            title=data.title,
        )

    def replace_text(
        self, principal: TenantPrincipal, source_id: UUID, data: TextReplace
    ) -> Source:
        """The edited text as a new version, and its facts looked for again."""
        source = self.get(principal, source_id)
        if source.media_type != TEXT_TYPE:
            raise ConflictError  # a document sent as a file
        self.replace(
            principal,
            source_id,
            filename=_text_name(data.title),
            media_type=TEXT_TYPE,
            data=data.text.encode(),
            title=data.title,
            version=data.version,
        )
        if self._default is not None:
            self.extract(principal, source_id)
        return self._source(principal, source_id)

    def remove(self, principal: TenantPrincipal, source_id: UUID) -> Source:
        """Purge the content and sections; the record and the approved facts' provenance remain."""
        self._require_manage(principal)
        source = self._source(principal, source_id)
        self._require_owner_or_uploader(principal, source)
        removed = self._repo.remove_source(principal, source_id)
        if removed is None:
            raise ConflictError
        return removed

    def get(self, principal: TenantPrincipal, source_id: UUID) -> Source:
        self._require_manage(principal)
        return self._source(principal, source_id)

    def list_sources(
        self, principal: TenantPrincipal, *, status: SourceStatus | None = None, limit: int = 50
    ) -> list[Source]:
        self._require_manage(principal)
        return self._repo.list_sources(principal, status=status, limit=limit)

    def content(self, principal: TenantPrincipal, source_id: UUID) -> tuple[Source, bytes]:
        """The ORIGINAL bytes, for download as an opaque attachment (never rendered or executed)."""
        self._require_manage(principal)
        source = self._source(principal, source_id)
        data = self._repo.get_content(principal, source_id)
        if data is None:
            raise TenantNotFoundError  # failed or removed sources have no content
        return source, data

    def sections(
        self, principal: TenantPrincipal, source_id: UUID, *, limit: int = 50, offset: int = 0
    ) -> list[Section]:
        self._require_manage(principal)
        self._source(principal, source_id)
        return self._repo.list_sections(principal, source_id, limit=limit, offset=offset)

    def search(
        self, principal: TenantPrincipal, query: str, limit: int = 10
    ) -> list[tuple[Section, Source]]:
        """Ranked excerpts of READY documents: untrusted content with its source."""
        self._require_manage(principal)
        return self._repo.search_sections(principal, query, limit)

    # ------------------------------------------------------------------ extraction

    def extract(
        self, principal: TenantPrincipal, source_id: UUID, extractor: str | None = None
    ) -> tuple[list[Proposal], ExtractionResult | None]:
        """Run an extractor over the sections and store the proposals (replacing pending ones)."""
        self._require_manage(principal)
        source = self._source(principal, source_id)
        if source.status is not SourceStatus.READY:
            raise ConflictError
        name = extractor or self._default
        chosen = self._extractors.get(name) if name else None
        if chosen is None:
            raise InvalidReferenceError
        sections = self._repo.list_sections(principal, source_id, limit=SECTION_PAGE, offset=0)
        try:
            result = chosen.extract(sections)
        except ExtractionError as error:
            self._repo.set_extraction(principal, source_id, ExtractionStatus.FAILED, error.code)
            telemetry.count("nexoro.knowledge.extraction", outcome="failed", error_code=error.code)
            return [], None
        except Exception:  # an extractor bug or hostile provider: a fixed code, nothing kept
            self._repo.set_extraction(
                principal, source_id, ExtractionStatus.FAILED, "extractor_error"
            )
            telemetry.count(
                "nexoro.knowledge.extraction", outcome="failed", error_code="extractor_error"
            )
            return [], None
        proposals = self._to_proposals(principal, chosen.name, sections, result.proposals)
        stored = self._repo.replace_pending_proposals(
            principal, source_id, source.version, proposals
        )
        if stored is None:
            raise ConflictError  # the document changed under the extraction
        code = (
            None
            if stored
            else (result.unknowns[0].code if result.unknowns else "insufficient_evidence")
        )
        self._repo.set_extraction(principal, source_id, ExtractionStatus.DONE, code)
        telemetry.count("nexoro.knowledge.extraction", outcome="done")
        return stored, result

    def _to_proposals(
        self,
        principal: TenantPrincipal,
        extractor: str,
        sections: Sequence[Section],
        facts: Sequence[ProposedFact],
    ) -> list[NewProposal]:
        by_id = {s.id: s for s in sections}
        seen: set[tuple[str, str | None, str, str]] = set()
        out: list[NewProposal] = []
        for fact in facts:
            section = by_id.get(fact.section_id)
            start = section.text.find(fact.quote) if section else -1
            key = (
                fact.category.value,
                fact.subject_ref,
                fact.fact_key,
                " ".join(fact.content.split()).casefold(),
            )
            if section is None or start < 0 or key in seen:
                continue  # unverifiable evidence, or the same fact twice
            seen.add(key)
            out.append(
                NewProposal(
                    category=fact.category, subject_ref=fact.subject_ref, fact_key=fact.fact_key,
                    content=fact.content, confidence=fact.confidence, extractor=extractor,
                    evidence=Evidence(section_id=section.id, quote=fact.quote, start=start, end=start + len(fact.quote)),
                    conflicts=self._conflicts(principal, fact),
                )
            )  # fmt: skip
        return out

    def _conflicts(self, principal: TenantPrincipal, fact: ProposedFact) -> list[Conflict]:
        """What the memory system already holds for the same subject and key."""
        found: list[Conflict] = []
        for memory in self._memories.active_by_key(
            principal, fact.category, fact.subject_ref, fact.fact_key
        ):
            if memory.conflicts_with is not None:
                continue
            kind = "duplicate" if _same(memory.content, fact.content) else "differs"
            found.append(
                Conflict(
                    kind=kind,
                    memory_id=memory.id,
                    verified=memory.verification.value == "verified",
                    existing=memory.content[:300],
                )  # fmt: skip
            )
        return found

    # ------------------------------------------------------------------ human verification

    def proposals(
        self,
        principal: TenantPrincipal,
        *,
        status: ProposalStatus | None = None,
        source_id: UUID | None = None,
        limit: int = 50,
    ) -> list[Proposal]:
        self._require_manage(principal)
        return self._repo.list_proposals(principal, status=status, source_id=source_id, limit=limit)

    def proposal(self, principal: TenantPrincipal, proposal_id: UUID) -> Proposal:
        self._require_manage(principal)
        found = self._repo.get_proposal(principal, proposal_id)
        if found is None:
            raise TenantNotFoundError
        return found

    def approve(
        self, principal: TenantPrincipal, proposal_id: UUID, replaces: UUID | None = None
    ) -> Proposal:
        """A human turns a pending proposal into a verified memory (or matches an identical one)."""
        proposal = self.proposal(principal, proposal_id)
        if proposal.status is not ProposalStatus.PENDING:
            raise ConflictError
        source = self._repo.get_source(principal, proposal.source_id)
        if (
            source is None
            or source.status is not SourceStatus.READY
            or source.version != proposal.source_version
        ):
            raise ConflictError  # the document it came from changed or is gone: stale
        current = self._conflicts(principal, self._as_fact(proposal))  # conflicts as they are NOW
        duplicate = next((c for c in current if c.kind == "duplicate"), None)
        if duplicate is not None:
            memory_id = duplicate.memory_id  # already known: link it, create nothing
        else:
            memory = self._memory.create_memory(
                principal,
                MemoryCreate(
                    category=proposal.category,
                    subject_ref=proposal.subject_ref,
                    fact_key=proposal.fact_key,
                    content=proposal.content,
                    source_kind=SourceKind.IMPORTED,
                    source_ref=f"knowledge:{proposal.source_id}:v{proposal.source_version}#{proposal.evidence.section_id}",
                    confidence=proposal.confidence,
                    replaces=replaces,
                ),
            )  # a verified fact elsewhere makes this a ConflictError unless ``replaces`` names it
            memory_id = memory.id
        decided = self._repo.decide_proposal(
            principal, proposal_id, ProposalStatus.APPROVED, memory_id
        )
        if decided is None:
            raise ConflictError  # decided by someone else at the same moment
        telemetry.count("nexoro.knowledge.proposals", decision="approved")
        return decided

    def reject(self, principal: TenantPrincipal, proposal_id: UUID) -> Proposal:
        self.proposal(principal, proposal_id)
        decided = self._repo.decide_proposal(principal, proposal_id, ProposalStatus.REJECTED, None)
        if decided is None:
            raise ConflictError
        telemetry.count("nexoro.knowledge.proposals", decision="rejected")
        return decided

    @staticmethod
    def _as_fact(proposal: Proposal) -> ProposedFact:
        return ProposedFact(
            category=proposal.category, subject_ref=proposal.subject_ref, fact_key=proposal.fact_key,
            content=proposal.content, quote=proposal.evidence.quote,
            section_id=proposal.evidence.section_id, confidence=proposal.confidence,
        )  # fmt: skip
