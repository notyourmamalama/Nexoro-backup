# ruff: noqa: E501 - long guarded conditions
"""Tenant-scoped knowledge storage (``kn1_0001``): sources with their original bytes, extracted
sections and fact proposals. Every method takes the verified ``TenantPrincipal`` and sees only that
tenant's rows. ``InMemoryRepository`` is for tests; ``app.knowledge.postgres`` is the real one.

The store is the clock. A source's content is replaced or purged atomically with its sections and
the supersession of its pending proposals, so a proposal can never outlive the text it quotes.
"""

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID, uuid4

from app.core.security.contracts import TenantPrincipal
from app.knowledge.models import (
    Conflict,
    Evidence,
    ExtractionStatus,
    Proposal,
    ProposalStatus,
    Section,
    Source,
    SourceStatus,
)
from app.knowledge.text import RawSection
from app.memory.models import MemoryCategory
from app.skills.errors import ConflictError


@dataclass(frozen=True)
class NewSource:
    title: str
    filename: str
    media_type: str
    size_bytes: int
    sha256: str


@dataclass(frozen=True)
class NewProposal:
    category: MemoryCategory
    subject_ref: str | None
    fact_key: str
    content: str
    evidence: Evidence
    confidence: int
    extractor: str
    conflicts: list[Conflict]


class KnowledgeRepository(Protocol):
    def insert_source(
        self,
        principal: TenantPrincipal,
        new: NewSource,
        content: bytes | None,
        sections: Sequence[RawSection],
        error_code: str | None,
    ) -> Source:
        """With ``error_code`` the source is stored as failed, without content or sections.
        ConflictError when an active source of this tenant has the same content hash."""
        ...

    def find_by_hash(self, principal: TenantPrincipal, sha256: str) -> Source | None: ...

    def get_source(self, principal: TenantPrincipal, source_id: UUID) -> Source | None: ...

    def list_sources(
        self, principal: TenantPrincipal, *, status: SourceStatus | None, limit: int
    ) -> list[Source]: ...

    def replace_content(
        self,
        principal: TenantPrincipal,
        source_id: UUID,
        expected_version: int,
        new: NewSource,
        content: bytes,
        sections: Sequence[RawSection],
    ) -> Source | None:
        """version + 1, new content and sections, pending proposals superseded; None if the version
        moved or the source is not ready."""
        ...

    def remove_source(self, principal: TenantPrincipal, source_id: UUID) -> Source | None:
        """Purge the content and sections, supersede pending proposals; None if already removed."""
        ...

    def get_content(self, principal: TenantPrincipal, source_id: UUID) -> bytes | None: ...

    def list_sections(
        self, principal: TenantPrincipal, source_id: UUID, *, limit: int, offset: int
    ) -> list[Section]: ...

    def source_titles(self, principal: TenantPrincipal, ids: Sequence[UUID]) -> dict[UUID, str]: ...

    def search_sections(
        self, principal: TenantPrincipal, query: str, limit: int
    ) -> list[tuple[Section, Source]]:
        """Ranked matches in READY sources only (never removed ones)."""
        ...

    def set_extraction(
        self,
        principal: TenantPrincipal,
        source_id: UUID,
        status: ExtractionStatus,
        code: str | None,
    ) -> None: ...

    def replace_pending_proposals(
        self,
        principal: TenantPrincipal,
        source_id: UUID,
        version: int,
        new: Sequence[NewProposal],
    ) -> list[Proposal] | None:
        """Older pending proposals of the source become superseded, then ``new`` are stored for
        this version. None when the source changed version meanwhile."""
        ...

    def get_proposal(self, principal: TenantPrincipal, proposal_id: UUID) -> Proposal | None: ...

    def list_proposals(
        self,
        principal: TenantPrincipal,
        *,
        status: ProposalStatus | None,
        source_id: UUID | None,
        limit: int,
    ) -> list[Proposal]: ...

    def decide_proposal(
        self,
        principal: TenantPrincipal,
        proposal_id: UUID,
        status: ProposalStatus,
        memory_id: UUID | None,
    ) -> Proposal | None:
        """pending -> approved or rejected, once; None when it is not pending any more."""
        ...


def _words(query: str) -> list[str]:
    return [w for w in query.casefold().split() if len(w) > 1 and w != "or"]


class InMemoryRepository:
    def __init__(self, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._sources: dict[tuple[UUID, UUID], Source] = {}
        self._content: dict[tuple[UUID, UUID], bytes] = {}
        self._sections: dict[tuple[UUID, UUID], list[Section]] = {}
        self._proposals: dict[tuple[UUID, UUID], Proposal] = {}

    # ------------------------------------------------------------------ helpers

    def _put(self, source: Source, **changes: object) -> Source:
        changed = source.model_copy(update={**changes, "updated_at": self._clock()})
        self._sources[(source.tenant_id, source.id)] = changed
        return changed

    def _make_sections(
        self, tenant: UUID, source_id: UUID, version: int, raw: Sequence[RawSection]
    ) -> list[Section]:
        return [
            Section(
                id=uuid4(), tenant_id=tenant, source_id=source_id, version=version, seq=i,
                heading=r.heading, text=r.text, char_count=len(r.text),
            )
            for i, r in enumerate(raw, start=1)
        ]  # fmt: skip

    def _supersede(self, tenant: UUID, source_id: UUID) -> None:
        for key, p in list(self._proposals.items()):
            if (
                p.tenant_id == tenant
                and p.source_id == source_id
                and p.status is ProposalStatus.PENDING
            ):
                self._proposals[key] = p.model_copy(update={"status": ProposalStatus.SUPERSEDED})

    # ------------------------------------------------------------------ sources

    def insert_source(
        self,
        principal: TenantPrincipal,
        new: NewSource,
        content: bytes | None,
        sections: Sequence[RawSection],
        error_code: str | None,
    ) -> Source:
        tenant, now = principal.tenant.tenant_id, self._clock()
        with self._lock:
            if error_code is None and any(
                s.tenant_id == tenant and s.sha256 == new.sha256 and s.status is SourceStatus.READY
                for s in self._sources.values()
            ):
                raise ConflictError  # the partial unique index in PostgreSQL
            source_id = uuid4()
            made = self._make_sections(tenant, source_id, 1, sections) if error_code is None else []
            source = Source(
                id=source_id, tenant_id=tenant, title=new.title, filename=new.filename,
                media_type=new.media_type, size_bytes=new.size_bytes, sha256=new.sha256,
                status=SourceStatus.FAILED if error_code else SourceStatus.READY,
                error_code=error_code, extraction_status=ExtractionStatus.NONE, extraction_code=None,
                version=1, section_count=len(made), created_by=principal.user_id,
                created_at=now, updated_at=now, removed_at=None,
            )  # fmt: skip
            self._sources[(tenant, source_id)] = source
            if error_code is None and content is not None:
                self._content[(tenant, source_id)] = content
                self._sections[(tenant, source_id)] = made
            return source

    def find_by_hash(self, principal: TenantPrincipal, sha256: str) -> Source | None:
        tenant = principal.tenant.tenant_id
        return next(
            (
                s
                for s in self._sources.values()
                if s.tenant_id == tenant and s.sha256 == sha256 and s.status is SourceStatus.READY
            ),
            None,
        )

    def get_source(self, principal: TenantPrincipal, source_id: UUID) -> Source | None:
        return self._sources.get((principal.tenant.tenant_id, source_id))

    def list_sources(
        self, principal: TenantPrincipal, *, status: SourceStatus | None, limit: int
    ) -> list[Source]:
        tenant = principal.tenant.tenant_id
        rows = [
            s
            for s in self._sources.values()
            if s.tenant_id == tenant and (status is None or s.status is status)
        ]
        rows.sort(key=lambda s: (s.created_at, str(s.id)), reverse=True)
        return rows[:limit]

    def replace_content(
        self,
        principal: TenantPrincipal,
        source_id: UUID,
        expected_version: int,
        new: NewSource,
        content: bytes,
        sections: Sequence[RawSection],
    ) -> Source | None:
        tenant = principal.tenant.tenant_id
        with self._lock:
            source = self._sources.get((tenant, source_id))
            if (
                source is None
                or source.status is not SourceStatus.READY
                or source.version != expected_version
            ):
                return None
            if any(
                s.tenant_id == tenant
                and s.sha256 == new.sha256
                and s.status is SourceStatus.READY
                and s.id != source_id
                for s in self._sources.values()
            ):
                raise ConflictError
            version = source.version + 1
            made = self._make_sections(tenant, source_id, version, sections)
            self._content[(tenant, source_id)] = content
            self._sections[(tenant, source_id)] = made
            self._supersede(tenant, source_id)
            return self._put(
                source, title=new.title, filename=new.filename, media_type=new.media_type,
                size_bytes=new.size_bytes, sha256=new.sha256, version=version,
                section_count=len(made), extraction_status=ExtractionStatus.NONE, extraction_code=None,
            )  # fmt: skip

    def remove_source(self, principal: TenantPrincipal, source_id: UUID) -> Source | None:
        tenant = principal.tenant.tenant_id
        with self._lock:
            source = self._sources.get((tenant, source_id))
            if source is None or source.status is SourceStatus.REMOVED:
                return None
            self._content.pop((tenant, source_id), None)
            self._sections.pop((tenant, source_id), None)
            self._supersede(tenant, source_id)
            return self._put(
                source, status=SourceStatus.REMOVED, removed_at=self._clock(), section_count=0
            )

    def get_content(self, principal: TenantPrincipal, source_id: UUID) -> bytes | None:
        return self._content.get((principal.tenant.tenant_id, source_id))

    # ------------------------------------------------------------------ sections

    def list_sections(
        self, principal: TenantPrincipal, source_id: UUID, *, limit: int, offset: int
    ) -> list[Section]:
        rows = self._sections.get((principal.tenant.tenant_id, source_id), [])
        return rows[offset : offset + limit]

    def source_titles(self, principal: TenantPrincipal, ids: Sequence[UUID]) -> dict[UUID, str]:
        tenant = principal.tenant.tenant_id
        return {i: s.title for i in ids if (s := self._sources.get((tenant, i))) is not None}

    def search_sections(
        self, principal: TenantPrincipal, query: str, limit: int
    ) -> list[tuple[Section, Source]]:
        tenant, words = principal.tenant.tenant_id, _words(query)
        if not words:
            return []
        scored: list[tuple[int, Section, Source]] = []
        for (t, source_id), sections in self._sections.items():
            source = self._sources.get((t, source_id))
            if t != tenant or source is None or source.status is not SourceStatus.READY:
                continue
            for section in sections:
                text = f"{section.heading or ''} {section.text}".casefold()
                hits = sum(1 for w in words if w in text)
                if hits:
                    scored.append((hits, section, source))
        scored.sort(key=lambda x: (-x[0], str(x[1].id)))
        return [(sec, src) for _, sec, src in scored[:limit]]

    def set_extraction(
        self,
        principal: TenantPrincipal,
        source_id: UUID,
        status: ExtractionStatus,
        code: str | None,
    ) -> None:
        with self._lock:
            source = self._sources.get((principal.tenant.tenant_id, source_id))
            if source is not None:
                self._put(source, extraction_status=status, extraction_code=code)

    # ------------------------------------------------------------------ proposals

    def replace_pending_proposals(
        self,
        principal: TenantPrincipal,
        source_id: UUID,
        version: int,
        new: Sequence[NewProposal],
    ) -> list[Proposal] | None:
        tenant, now = principal.tenant.tenant_id, self._clock()
        with self._lock:
            source = self._sources.get((tenant, source_id))
            if (
                source is None
                or source.status is not SourceStatus.READY
                or source.version != version
            ):
                return None
            self._supersede(tenant, source_id)
            out: list[Proposal] = []
            for n in new:
                proposal = Proposal(
                    id=uuid4(), tenant_id=tenant, source_id=source_id, source_version=version,
                    category=n.category, subject_ref=n.subject_ref, fact_key=n.fact_key,
                    content=n.content, evidence=n.evidence, confidence=n.confidence,
                    extractor=n.extractor, status=ProposalStatus.PENDING, conflicts=n.conflicts,
                    memory_id=None, decided_by=None, decided_at=None, created_at=now,
                )  # fmt: skip
                self._proposals[(tenant, proposal.id)] = proposal
                out.append(proposal)
            return out

    def get_proposal(self, principal: TenantPrincipal, proposal_id: UUID) -> Proposal | None:
        return self._proposals.get((principal.tenant.tenant_id, proposal_id))

    def list_proposals(
        self,
        principal: TenantPrincipal,
        *,
        status: ProposalStatus | None,
        source_id: UUID | None,
        limit: int,
    ) -> list[Proposal]:
        tenant = principal.tenant.tenant_id
        rows = [
            p
            for p in self._proposals.values()
            if p.tenant_id == tenant
            and (status is None or p.status is status)
            and (source_id is None or p.source_id == source_id)
        ]
        rows.sort(key=lambda p: (p.created_at, str(p.id)), reverse=True)
        return rows[:limit]

    def decide_proposal(
        self,
        principal: TenantPrincipal,
        proposal_id: UUID,
        status: ProposalStatus,
        memory_id: UUID | None,
    ) -> Proposal | None:
        tenant = principal.tenant.tenant_id
        with self._lock:
            proposal = self._proposals.get((tenant, proposal_id))
            if proposal is None or proposal.status is not ProposalStatus.PENDING:
                return None
            decided = proposal.model_copy(
                update={
                    "status": status,
                    "memory_id": memory_id,
                    "decided_by": principal.user_id,
                    "decided_at": self._clock(),
                }
            )
            self._proposals[(tenant, proposal_id)] = decided
            return decided
