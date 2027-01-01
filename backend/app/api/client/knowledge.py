"""Knowledge routes under ``/api/v1/client/tenants/{tenant_id}``: documents, their extracted
sections, fact proposals and their human verification, search, and the bounded context package.

Owners and members only. Uploads are the raw request body (the ``Content-Type`` is the declared
media type, the file name is a query parameter), so no multipart parser dependency is needed; the
size is capped while reading. Document content is untrusted data everywhere: it is returned labelled
as such and the original is only ever served as an opaque attachment."""

import re
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from starlette.concurrency import run_in_threadpool

from app.api.client.memory import get_memory_repository, get_memory_service
from app.api.client.tasks import get_task_repository
from app.api.deps import no_store, parse_tenant_id, require, require_uploads
from app.core.security.contracts import Permission, TenantPrincipal
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.knowledge.models import (
    MAX_BYTES,
    ApproveRequest,
    ContextPackage,
    ExtractionOut,
    ProposalOut,
    ProposalStatus,
    SectionHit,
    SectionOut,
    SourceOut,
    SourceStatus,
    TextCreate,
    TextReplace,
)
from app.knowledge.repository import KnowledgeRepository
from app.knowledge.retrieval import ContextBuilder
from app.knowledge.service import KnowledgeService, proposal_out
from app.memory.repository import MemoryRepository
from app.memory.service import MemoryService
from app.tasks.repository import TaskRepository

router = APIRouter(
    prefix="/api/v1/client/tenants/{tenant_id}",
    tags=["knowledge"],
    dependencies=[Depends(no_store)],
)

Principal = Annotated[TenantPrincipal, Depends(require(Permission.TENANT_READ))]
Limit = Annotated[int, Query(ge=1, le=200)]
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]")


def get_knowledge_repository(request: Request) -> KnowledgeRepository:
    """The repository ``create_app(knowledge=...)`` installed; with none, 503 (no fallback)."""
    installed: KnowledgeRepository | None = getattr(request.app.state, "knowledge_repository", None)
    if installed is None:
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
    return installed


def get_knowledge_service(
    repository: Annotated[KnowledgeRepository, Depends(get_knowledge_repository)],
    memory: Annotated[MemoryService, Depends(get_memory_service)],
    memories: Annotated[MemoryRepository, Depends(get_memory_repository)],
    request: Request,
) -> KnowledgeService:
    return KnowledgeService(
        repository, memory, memories, getattr(request.app.state, "fact_extractors", ())
    )


def get_context_builder(
    repository: Annotated[KnowledgeRepository, Depends(get_knowledge_repository)],
    memories: Annotated[MemoryRepository, Depends(get_memory_repository)],
    tasks: Annotated[TaskRepository, Depends(get_task_repository)],
) -> ContextBuilder:
    return ContextBuilder(memories, repository, tasks)


Service = Annotated[KnowledgeService, Depends(get_knowledge_service)]
Builder = Annotated[ContextBuilder, Depends(get_context_builder)]


def _uuid(raw: str) -> UUID:
    return parse_tenant_id(raw)


async def _body(request: Request) -> bytes:
    """The raw body, refused as soon as it passes the size limit (a declared length first)."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_BYTES:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "Payload too large")
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BYTES:
            raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "Payload too large")
        chunks.append(chunk)
    return b"".join(chunks)


def _media_type(request: Request) -> str:
    return request.headers.get("content-type", "").split(";")[0].strip().lower()


# ---------------------------------------------------------------------- sources


@router.post(
    "/knowledge/sources", response_model=SourceOut, dependencies=[Depends(require_uploads)]
)
async def upload_source(
    request: Request,
    response: Response,
    principal: Principal,
    service: Service,
    filename: Annotated[str, Query(min_length=1, max_length=200)],
    title: Annotated[str | None, Query(max_length=200)] = None,
    extract: bool = True,
) -> SourceOut:
    data = await _body(request)
    source, created = await run_in_threadpool(
        lambda: service.ingest(
            principal,
            filename=filename,
            media_type=_media_type(request),
            data=data,
            title=title,
            extract=extract,
        )
    )
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return SourceOut.model_validate(source.model_dump(exclude={"tenant_id"}))


@router.put(
    "/knowledge/sources/{source_id}",
    response_model=SourceOut,
    dependencies=[Depends(require_uploads)],
)
async def replace_source(
    source_id: str,
    request: Request,
    principal: Principal,
    service: Service,
    filename: Annotated[str, Query(min_length=1, max_length=200)],
    title: Annotated[str | None, Query(max_length=200)] = None,
) -> SourceOut:
    data = await _body(request)
    source = await run_in_threadpool(
        lambda: service.replace(
            principal,
            _uuid(source_id),
            filename=filename,
            media_type=_media_type(request),
            data=data,
            title=title,
        )
    )
    return SourceOut.model_validate(source.model_dump(exclude={"tenant_id"}))


# Text a person types or pastes is no file, so the upload switch does not cover it.
@router.post("/knowledge/texts", response_model=SourceOut)
def add_text(
    response: Response, principal: Principal, service: Service, body: TextCreate
) -> SourceOut:
    source, created = service.add_text(principal, body)
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return SourceOut.model_validate(source.model_dump(exclude={"tenant_id"}))


@router.put("/knowledge/texts/{source_id}", response_model=SourceOut)
def replace_text(
    source_id: str, principal: Principal, service: Service, body: TextReplace
) -> SourceOut:
    source = service.replace_text(principal, _uuid(source_id), body)
    return SourceOut.model_validate(source.model_dump(exclude={"tenant_id"}))


@router.get("/knowledge/sources", response_model=list[SourceOut])
def list_sources(
    principal: Principal,
    service: Service,
    source_status: Annotated[SourceStatus | None, Query(alias="status")] = None,
    limit: Limit = 50,
) -> list[SourceOut]:
    rows = service.list_sources(principal, status=source_status, limit=limit)
    return [SourceOut.model_validate(s.model_dump(exclude={"tenant_id"})) for s in rows]


@router.get("/knowledge/sources/{source_id}", response_model=SourceOut)
def read_source(source_id: str, principal: Principal, service: Service) -> SourceOut:
    source = service.get(principal, _uuid(source_id))
    return SourceOut.model_validate(source.model_dump(exclude={"tenant_id"}))


@router.delete("/knowledge/sources/{source_id}", response_model=SourceOut)
def remove_source(source_id: str, principal: Principal, service: Service) -> SourceOut:
    source = service.remove(principal, _uuid(source_id))
    return SourceOut.model_validate(source.model_dump(exclude={"tenant_id"}))


@router.get("/knowledge/sources/{source_id}/content")
def download_source(source_id: str, principal: Principal, service: Service) -> Response:
    """The original bytes, as an opaque attachment: never rendered, never sniffed."""
    source, data = service.content(principal, _uuid(source_id))
    name = _SAFE_NAME.sub("_", source.filename)[:100] or "document"
    return Response(
        content=data,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
            "Cache-Control": "no-store",  # a returned Response skips the router's no_store
        },
    )


@router.get("/knowledge/sources/{source_id}/sections", response_model=list[SectionOut])
def list_sections(
    source_id: str,
    principal: Principal,
    service: Service,
    limit: Limit = 50,
    offset: Annotated[int, Query(ge=0, le=10_000)] = 0,
) -> list[SectionOut]:
    rows = service.sections(principal, _uuid(source_id), limit=limit, offset=offset)
    return [SectionOut.model_validate(s.model_dump(exclude={"tenant_id"})) for s in rows]


@router.post("/knowledge/sources/{source_id}/extract", response_model=ExtractionOut)
def extract_source(
    source_id: str,
    principal: Principal,
    service: Service,
    extractor: Annotated[str | None, Query(max_length=64)] = None,
) -> ExtractionOut:
    proposals, result = service.extract(principal, _uuid(source_id), extractor)
    return ExtractionOut(
        source_id=_uuid(source_id),
        extractor=proposals[0].extractor if proposals else (extractor or ""),
        proposals=[proposal_out(p) for p in proposals],
        unknowns=list(result.unknowns) if result else [],
    )


# ---------------------------------------------------------------------- proposals and verification


@router.get("/knowledge/proposals", response_model=list[ProposalOut])
def list_proposals(
    principal: Principal,
    service: Service,
    proposal_status: Annotated[ProposalStatus | None, Query(alias="status")] = None,
    source_id: UUID | None = None,
    limit: Limit = 50,
) -> list[ProposalOut]:
    rows = service.proposals(principal, status=proposal_status, source_id=source_id, limit=limit)
    return [proposal_out(p) for p in rows]


@router.get("/knowledge/proposals/{proposal_id}", response_model=ProposalOut)
def read_proposal(proposal_id: str, principal: Principal, service: Service) -> ProposalOut:
    return proposal_out(service.proposal(principal, _uuid(proposal_id)))


@router.post("/knowledge/proposals/{proposal_id}/approve", response_model=ProposalOut)
def approve_proposal(
    proposal_id: str, principal: Principal, service: Service, body: ApproveRequest | None = None
) -> ProposalOut:
    replaces = body.replaces if body else None
    return proposal_out(service.approve(principal, _uuid(proposal_id), replaces))


@router.post("/knowledge/proposals/{proposal_id}/reject", response_model=ProposalOut)
def reject_proposal(proposal_id: str, principal: Principal, service: Service) -> ProposalOut:
    return proposal_out(service.reject(principal, _uuid(proposal_id)))


# ---------------------------------------------------------------------- retrieval


@router.get("/knowledge/search", response_model=list[SectionHit])
def search_knowledge(
    principal: Principal,
    service: Service,
    q: Annotated[str, Query(min_length=1, max_length=500)],
    limit: Annotated[int, Query(ge=1, le=20)] = 10,
) -> list[SectionHit]:
    hits = service.search(principal, q, limit)
    return [
        SectionHit(
            section=SectionOut.model_validate(s.model_dump(exclude={"tenant_id"})),
            source_title=src.title,
            source_version=src.version,
        )
        for s, src in hits
    ]


@router.get("/knowledge/context", response_model=ContextPackage)
def context_package(
    principal: Principal,
    builder: Builder,
    query: Annotated[str, Query(min_length=1, max_length=500)],
    subject_ref: Annotated[str | None, Query(pattern=r"^[A-Za-z0-9._:@-]{1,128}$")] = None,
    conversation_id: UUID | None = None,
) -> ContextPackage:
    """What an agent would be given for this query: bounded, attributed, trust-labelled."""
    return builder.build(principal, query, subject_ref=subject_ref, conversation_id=conversation_id)
