# ruff: noqa: S608, E501 - interpolations are module constants or fixed fragments, never input
"""PostgreSQL knowledge repository as ``nexoro_app`` (DECISIONS S3b, migration ``kn1_0001``).

One transaction per call under the signed tenant context; RLS isolates the tenant and every
statement also names ``tenant_id``. Replacing or removing a source, its blob, its sections and the
supersession of its pending proposals commit together. Search is ``websearch_to_tsquery`` (never
raises on user text) over the generated ``tsvector``; every value is a bound parameter."""

from collections.abc import Sequence
from typing import Any
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb
from sqlalchemy.engine import Connection, Engine

from app.core.security.contracts import TenantNotFoundError, TenantPrincipal
from app.db.tenant_context import TenantContextSigner
from app.db.tenant_tx import run_in_tenant_transaction
from app.knowledge.models import (
    ExtractionStatus,
    Proposal,
    ProposalStatus,
    Section,
    Source,
    SourceStatus,
)
from app.knowledge.repository import NewProposal, NewSource
from app.knowledge.text import RawSection
from app.memory.postgres import Row, _build, _corrupt, _one, _rows
from app.skills.errors import ConflictError

_SOURCE_COLUMNS = (
    "id, tenant_id, title, filename, media_type, size_bytes, sha256, status, error_code, "
    "extraction_status, extraction_code, version, section_count, created_by, created_at, "
    "updated_at, removed_at"
).split(", ")
_SECTION_COLUMNS = "id, tenant_id, source_id, version, seq, heading, text, char_count".split(", ")
_PROPOSAL_COLUMNS = (
    "id, tenant_id, source_id, source_version, category, subject_ref, fact_key, content, "
    "evidence, confidence, extractor, status, conflicts, memory_id, decided_by, decided_at, "
    "created_at"
).split(", ")
SOURCE, SECTION, PROPOSAL = (
    ", ".join(c) for c in (_SOURCE_COLUMNS, _SECTION_COLUMNS, _PROPOSAL_COLUMNS)
)
_SOURCE_AS = ", ".join(f"src.{c}" for c in _SOURCE_COLUMNS)
_SECTION_AS = ", ".join(f"s.{c}" for c in _SECTION_COLUMNS)

_INSERT_SOURCE = (
    "INSERT INTO nexoro.knowledge_sources (id, tenant_id, title, filename, media_type, size_bytes, "
    "sha256, status, error_code, section_count, created_by) "
    f"VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING {SOURCE}"
)
_INSERT_BLOB = (
    "INSERT INTO nexoro.knowledge_blobs (source_id, tenant_id, content) VALUES (%s, %s, %s)"
)
_INSERT_SECTION = (
    "INSERT INTO nexoro.knowledge_sections (id, tenant_id, source_id, version, seq, heading, text, "
    "char_count) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
)
_FIND_HASH = f"SELECT {SOURCE} FROM nexoro.knowledge_sources WHERE tenant_id = %s AND sha256 = %s AND status = 'ready'"
_GET_SOURCE = f"SELECT {SOURCE} FROM nexoro.knowledge_sources WHERE tenant_id = %s AND id = %s"
_REPLACE_SOURCE = (
    "UPDATE nexoro.knowledge_sources SET title = %s, filename = %s, media_type = %s, size_bytes = %s, "
    "sha256 = %s, version = version + 1, section_count = %s, extraction_status = 'none', "
    "extraction_code = NULL, updated_at = pg_catalog.now() "
    "WHERE tenant_id = %s AND id = %s AND status = 'ready' AND version = %s "
    f"RETURNING {SOURCE}"
)
_REPLACE_BLOB = (
    "UPDATE nexoro.knowledge_blobs SET content = %s WHERE tenant_id = %s AND source_id = %s"
)
_PURGE_SECTIONS = "DELETE FROM nexoro.knowledge_sections WHERE tenant_id = %s AND source_id = %s"
_PURGE_BLOB = "DELETE FROM nexoro.knowledge_blobs WHERE tenant_id = %s AND source_id = %s"
_REMOVE_SOURCE = (
    "UPDATE nexoro.knowledge_sources SET status = 'removed', removed_at = pg_catalog.now(), "
    "section_count = 0, updated_at = pg_catalog.now() WHERE tenant_id = %s AND id = %s "
    f"AND status <> 'removed' RETURNING {SOURCE}"
)
_SUPERSEDE = (
    "UPDATE nexoro.knowledge_proposals SET status = 'superseded' WHERE tenant_id = %s "
    "AND source_id = %s AND status = 'pending'"
)
_GET_CONTENT = (
    "SELECT b.content FROM nexoro.knowledge_blobs AS b JOIN nexoro.knowledge_sources AS src "
    "ON src.id = b.source_id AND src.tenant_id = b.tenant_id "
    "WHERE b.tenant_id = %s AND b.source_id = %s AND src.status = 'ready'"
)
_LIST_SECTIONS = (
    f"SELECT {SECTION} FROM nexoro.knowledge_sections WHERE tenant_id = %s AND source_id = %s "
    "ORDER BY seq LIMIT %s OFFSET %s"
)
_SEARCH = (
    f"SELECT {_SECTION_AS}, {_SOURCE_AS} FROM nexoro.knowledge_sections AS s "
    "JOIN nexoro.knowledge_sources AS src ON src.id = s.source_id AND src.tenant_id = s.tenant_id, "
    "pg_catalog.websearch_to_tsquery('simple', %s) AS q "
    "WHERE s.tenant_id = %s AND src.status = 'ready' AND s.text_tsv @@ q "
    "ORDER BY pg_catalog.ts_rank(s.text_tsv, q) DESC, s.id LIMIT %s"
)
_SET_EXTRACTION = (
    "UPDATE nexoro.knowledge_sources SET extraction_status = %s, extraction_code = %s, "
    "updated_at = pg_catalog.now() WHERE tenant_id = %s AND id = %s"
)
_LOCK_SOURCE = "SELECT status, version FROM nexoro.knowledge_sources WHERE tenant_id = %s AND id = %s FOR UPDATE"
_INSERT_PROPOSAL = (
    "INSERT INTO nexoro.knowledge_proposals (id, tenant_id, source_id, source_version, category, "
    "subject_ref, fact_key, content, evidence, confidence, extractor, conflicts) "
    f"VALUES ({', '.join(['%s'] * 12)}) RETURNING {PROPOSAL}"
)
_GET_PROPOSAL = (
    f"SELECT {PROPOSAL} FROM nexoro.knowledge_proposals WHERE tenant_id = %s AND id = %s"
)
_DECIDE = (
    "UPDATE nexoro.knowledge_proposals SET status = %s, memory_id = %s, decided_by = %s, "
    "decided_at = pg_catalog.now() WHERE tenant_id = %s AND id = %s AND status = 'pending' "
    f"RETURNING {PROPOSAL}"
)
_KNOWN = {"23505": ConflictError, "23503": TenantNotFoundError}


def _source(row: Row, tenant: UUID) -> Source:
    return _build(Source, _SOURCE_COLUMNS, row, tenant)


def _section(row: Row, tenant: UUID) -> Section:
    return _build(Section, _SECTION_COLUMNS, row, tenant)


def _proposal(row: Row, tenant: UUID) -> Proposal:
    return _build(Proposal, _PROPOSAL_COLUMNS, row, tenant)


def _insert_sections(
    c: Connection, tenant: UUID, source_id: UUID, version: int, sections: Sequence[RawSection]
) -> None:
    for seq, raw in enumerate(sections, start=1):
        c.exec_driver_sql(
            _INSERT_SECTION,
            (uuid4(), tenant, source_id, version, seq, raw.heading, raw.text, len(raw.text)),
        )


class PostgresKnowledgeRepository:
    def __init__(self, engine: Engine, signer: TenantContextSigner) -> None:
        self._engine = engine
        self._signer = signer

    def _run(self, principal: TenantPrincipal, work: Any) -> Any:
        return run_in_tenant_transaction(self._engine, self._signer, principal, work, _KNOWN)

    # ------------------------------------------------------------------ sources

    def insert_source(
        self,
        principal: TenantPrincipal,
        new: NewSource,
        content: bytes | None,
        sections: Sequence[RawSection],
        error_code: str | None,
    ) -> Source:
        tenant = principal.tenant.tenant_id
        source_id = uuid4()
        failed = error_code is not None
        params = (
            source_id, tenant, new.title, new.filename, new.media_type, new.size_bytes, new.sha256,
            "failed" if failed else "ready", error_code, 0 if failed else len(sections), principal.user_id,
        )  # fmt: skip

        def work(c: Connection) -> Source:
            row = _one(_rows(c, _INSERT_SOURCE, params))
            if row is None:
                raise _corrupt()
            if not failed and content is not None:
                c.exec_driver_sql(_INSERT_BLOB, (source_id, tenant, content))
                _insert_sections(c, tenant, source_id, 1, sections)
            return _source(row, tenant)

        result: Source = self._run(principal, work)
        return result

    def find_by_hash(self, principal: TenantPrincipal, sha256: str) -> Source | None:
        tenant = principal.tenant.tenant_id
        rows: list[Row] = self._run(principal, lambda c: _rows(c, _FIND_HASH, (tenant, sha256)))
        found = _one(rows)
        return _source(found, tenant) if found else None

    def get_source(self, principal: TenantPrincipal, source_id: UUID) -> Source | None:
        tenant = principal.tenant.tenant_id
        rows: list[Row] = self._run(principal, lambda c: _rows(c, _GET_SOURCE, (tenant, source_id)))
        found = _one(rows)
        return _source(found, tenant) if found else None

    def list_sources(
        self, principal: TenantPrincipal, *, status: SourceStatus | None, limit: int
    ) -> list[Source]:
        tenant = principal.tenant.tenant_id
        where, params = ["tenant_id = %s"], [tenant]
        if status is not None:
            where.append("status = %s")
            params.append(status.value)  # type: ignore[arg-type]
        sql = f"SELECT {SOURCE} FROM nexoro.knowledge_sources WHERE {' AND '.join(where)} ORDER BY created_at DESC, id DESC LIMIT %s"
        args = (*params, limit)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, args))
        return [_source(r, tenant) for r in rows]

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
        params = (
            new.title,
            new.filename,
            new.media_type,
            new.size_bytes,
            new.sha256,
            len(sections),
            tenant,
            source_id,
            expected_version,
        )

        def work(c: Connection) -> Source | None:
            row = _one(_rows(c, _REPLACE_SOURCE, params))
            if row is None:
                return None  # the version moved, or it is not ready
            source = _source(row, tenant)
            c.exec_driver_sql(_REPLACE_BLOB, (content, tenant, source_id))
            c.exec_driver_sql(_PURGE_SECTIONS, (tenant, source_id))
            _insert_sections(c, tenant, source_id, source.version, sections)
            c.exec_driver_sql(_SUPERSEDE, (tenant, source_id))
            return source

        result: Source | None = self._run(principal, work)
        return result

    def remove_source(self, principal: TenantPrincipal, source_id: UUID) -> Source | None:
        tenant = principal.tenant.tenant_id

        def work(c: Connection) -> Source | None:
            row = _one(_rows(c, _REMOVE_SOURCE, (tenant, source_id)))
            if row is None:
                return None
            c.exec_driver_sql(_PURGE_BLOB, (tenant, source_id))
            c.exec_driver_sql(_PURGE_SECTIONS, (tenant, source_id))
            c.exec_driver_sql(_SUPERSEDE, (tenant, source_id))
            return _source(row, tenant)

        result: Source | None = self._run(principal, work)
        return result

    def get_content(self, principal: TenantPrincipal, source_id: UUID) -> bytes | None:
        tenant = principal.tenant.tenant_id
        rows: list[Row] = self._run(
            principal, lambda c: _rows(c, _GET_CONTENT, (tenant, source_id))
        )
        found = _one(rows)
        return bytes(found[0]) if found else None

    # ------------------------------------------------------------------ sections

    def list_sections(
        self, principal: TenantPrincipal, source_id: UUID, *, limit: int, offset: int
    ) -> list[Section]:
        tenant = principal.tenant.tenant_id
        args = (tenant, source_id, limit, offset)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, _LIST_SECTIONS, args))
        return [_section(r, tenant) for r in rows]

    def source_titles(self, principal: TenantPrincipal, ids: Sequence[UUID]) -> dict[UUID, str]:
        sql = "SELECT id, title FROM nexoro.knowledge_sources WHERE tenant_id = %s AND id = ANY(%s)"
        args = (principal.tenant.tenant_id, list(ids))
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, args))
        return {r[0]: r[1] for r in rows}

    def search_sections(
        self, principal: TenantPrincipal, query: str, limit: int
    ) -> list[tuple[Section, Source]]:
        tenant = principal.tenant.tenant_id
        if not query.strip():
            return []
        args = (query, tenant, limit)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, _SEARCH, args))
        n = len(_SECTION_COLUMNS)
        return [(_section(r[:n], tenant), _source(r[n:], tenant)) for r in rows]

    def set_extraction(
        self,
        principal: TenantPrincipal,
        source_id: UUID,
        status: ExtractionStatus,
        code: str | None,
    ) -> None:
        args = (status.value, code, principal.tenant.tenant_id, source_id)
        self._run(principal, lambda c: c.exec_driver_sql(_SET_EXTRACTION, args))

    # ------------------------------------------------------------------ proposals

    def replace_pending_proposals(
        self,
        principal: TenantPrincipal,
        source_id: UUID,
        version: int,
        new: Sequence[NewProposal],
    ) -> list[Proposal] | None:
        tenant = principal.tenant.tenant_id

        def work(c: Connection) -> list[Proposal] | None:
            locked = _one(_rows(c, _LOCK_SOURCE, (tenant, source_id)))
            if locked is None or locked[0] != "ready" or int(locked[1]) != version:
                return None
            c.exec_driver_sql(_SUPERSEDE, (tenant, source_id))
            out: list[Proposal] = []
            for n in new:
                params = (
                    uuid4(), tenant, source_id, version, n.category.value, n.subject_ref, n.fact_key,
                    n.content, Jsonb(n.evidence.model_dump(mode="json")), n.confidence, n.extractor,
                    Jsonb([x.model_dump(mode="json") for x in n.conflicts]),
                )  # fmt: skip
                row = _one(_rows(c, _INSERT_PROPOSAL, params))
                if row is None:
                    raise _corrupt()
                out.append(_proposal(row, tenant))
            return out

        result: list[Proposal] | None = self._run(principal, work)
        return result

    def get_proposal(self, principal: TenantPrincipal, proposal_id: UUID) -> Proposal | None:
        tenant = principal.tenant.tenant_id
        rows: list[Row] = self._run(
            principal, lambda c: _rows(c, _GET_PROPOSAL, (tenant, proposal_id))
        )
        found = _one(rows)
        return _proposal(found, tenant) if found else None

    def list_proposals(
        self,
        principal: TenantPrincipal,
        *,
        status: ProposalStatus | None,
        source_id: UUID | None,
        limit: int,
    ) -> list[Proposal]:
        tenant = principal.tenant.tenant_id
        where: list[str] = ["tenant_id = %s"]
        params: list[Any] = [tenant]
        for column, value in (
            ("status", status.value if status else None),
            ("source_id", source_id),
        ):
            if value is not None:
                where.append(f"{column} = %s")
                params.append(value)
        sql = f"SELECT {PROPOSAL} FROM nexoro.knowledge_proposals WHERE {' AND '.join(where)} ORDER BY created_at DESC, id DESC LIMIT %s"
        args = (*params, limit)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, args))
        return [_proposal(r, tenant) for r in rows]

    def decide_proposal(
        self,
        principal: TenantPrincipal,
        proposal_id: UUID,
        status: ProposalStatus,
        memory_id: UUID | None,
    ) -> Proposal | None:
        tenant = principal.tenant.tenant_id
        args = (status.value, memory_id, principal.user_id, tenant, proposal_id)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, _DECIDE, args))
        found = _one(rows)
        return _proposal(found, tenant) if found else None
