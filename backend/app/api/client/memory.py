"""Memory, conversation and context routes under ``/api/v1/client/tenants/{tenant_id}``.
Guarded like every client route; the service decides who may see or change what."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import AwareDatetime

from app.agents.repository import AgentRepository
from app.api.client.agents import get_agent_repository
from app.api.deps import no_store, parse_tenant_id, require
from app.continuity.safety import looks_secret
from app.core.security.contracts import Permission, TenantPrincipal
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.files.models import file_out
from app.files.service import FileService
from app.memory.models import (
    SUBJECT_PATTERN,
    ContextBundle,
    ContextRequest,
    ConversationCreate,
    ConversationOut,
    ConversationRename,
    MemoryCategory,
    MemoryCorrect,
    MemoryCreate,
    MemoryOut,
    MemoryStatus,
    MessageCreate,
    MessageOut,
    SummaryCreate,
    SummaryOut,
)
from app.memory.repository import MemoryRepository
from app.memory.service import (
    MemoryService,
    conversation_out,
    memory_out,
    message_out,
    summary_out,
)

router = APIRouter(
    prefix="/api/v1/client/tenants/{tenant_id}",
    tags=["memory"],
    dependencies=[Depends(no_store)],
)

Principal = Annotated[TenantPrincipal, Depends(require(Permission.TENANT_READ))]
Limit = Annotated[int, Query(ge=1, le=200)]
_NO_ID = UUID(int=0)
Search = Annotated[str, Query(max_length=200, pattern="^[^\\x00]*$")]
Subject = Annotated[str | None, Query(pattern=SUBJECT_PATTERN)]


def get_memory_repository(request: Request) -> MemoryRepository:
    """The repository ``create_app(memory=...)`` installed; with none, 503 (no fallback)."""
    installed: MemoryRepository | None = getattr(request.app.state, "memory_repository", None)
    if installed is None:
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
    return installed


def get_memory_service(
    repository: Annotated[MemoryRepository, Depends(get_memory_repository)],
    agents: Annotated[AgentRepository, Depends(get_agent_repository)],
) -> MemoryService:
    return MemoryService(repository, agents)


Service = Annotated[MemoryService, Depends(get_memory_service)]


def get_optional_file_service(request: Request, memory: Service) -> FileService | None:
    """The file service when storage is configured, else None (no attachments are shown)."""
    repository = getattr(request.app.state, "file_repository", None)
    storage = getattr(request.app.state, "file_storage", None)
    if repository is None or storage is None:
        return None
    return FileService(
        repository, storage, memory, getattr(request.app.state, "file_settings", None)
    )


OptionalFiles = Annotated[FileService | None, Depends(get_optional_file_service)]


def _uuid(raw: str) -> UUID:
    """A malformed id is a 404 like an unknown one (``parse_tenant_id`` is the strict parser)."""
    return parse_tenant_id(raw)


# ---------------------------------------------------------------------- memories


def _refuse_secret(text: str) -> None:
    """A note is given to agents and models, so it is no place for a password or a key."""
    if looks_secret(text):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "looks_like_secret")


@router.post("/memories", response_model=MemoryOut, status_code=status.HTTP_201_CREATED)
def create_memory(principal: Principal, service: Service, body: MemoryCreate) -> MemoryOut:
    _refuse_secret(body.content)
    return memory_out(service.create_memory(principal, body))


@router.get("/memories", response_model=list[MemoryOut])
def list_memories(
    principal: Principal,
    service: Service,
    category: MemoryCategory | None = None,
    subject_ref: Subject = None,
    memory_status: Annotated[MemoryStatus | None, Query(alias="status")] = None,
    include_expired: bool = False,
    limit: Limit = 50,
    document: UUID | None = None,
    q: Search = "",
    before: AwareDatetime | None = None,
    before_id: UUID = _NO_ID,
) -> list[MemoryOut]:
    """The newest first. ``before`` and ``before_id`` (``created_at`` and id of the last note of a
    page) give the next page."""
    rows = service.list_memories(
        principal,
        category=category,
        subject_ref=subject_ref,
        status=memory_status,
        include_expired=include_expired,
        limit=limit,
        document=document,
        search=q.strip(),
        before=None if before is None else (before, before_id),
    )
    return [memory_out(m) for m in rows]


@router.get("/memories/{memory_id}", response_model=MemoryOut)
def read_memory(memory_id: str, principal: Principal, service: Service) -> MemoryOut:
    return memory_out(service.get_memory(principal, _uuid(memory_id)))


@router.post(
    "/memories/{memory_id}/correct", response_model=MemoryOut, status_code=status.HTTP_201_CREATED
)
def correct_memory(
    memory_id: str, principal: Principal, service: Service, body: MemoryCorrect
) -> MemoryOut:
    _refuse_secret(body.content)
    return memory_out(service.correct_memory(principal, _uuid(memory_id), body))


@router.post("/memories/{memory_id}/archive", response_model=MemoryOut)
def archive_memory(memory_id: str, principal: Principal, service: Service) -> MemoryOut:
    return memory_out(service.archive_memory(principal, _uuid(memory_id)))


@router.delete("/memories/{memory_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_memory(memory_id: str, principal: Principal, service: Service) -> Response:
    service.delete_memory(principal, _uuid(memory_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------- conversations


@router.post("/conversations", response_model=ConversationOut, status_code=status.HTTP_201_CREATED)
def create_conversation(
    principal: Principal, service: Service, body: ConversationCreate
) -> ConversationOut:
    return conversation_out(service.create_conversation(principal, body))


@router.get("/conversations", response_model=list[ConversationOut])
def list_conversations(
    principal: Principal,
    service: Service,
    subject_ref: Subject = None,
    limit: Limit = 50,
    q: Search = "",
    before: AwareDatetime | None = None,
    before_id: UUID = _NO_ID,
) -> list[ConversationOut]:
    """The last used first. ``before`` and ``before_id`` (``last_message_at`` and id of the last
    chat of a page) give the next page."""
    rows = service.list_conversations(
        principal,
        subject_ref,
        limit,
        search=q.strip(),
        before=None if before is None else (before, before_id),
    )
    return [conversation_out(c) for c in rows]


@router.get("/conversations/{conversation_id}", response_model=ConversationOut)
def read_conversation(
    conversation_id: str, principal: Principal, service: Service
) -> ConversationOut:
    return conversation_out(service.get_conversation(principal, _uuid(conversation_id)))


@router.patch("/conversations/{conversation_id}", response_model=ConversationOut)
def rename_conversation(
    conversation_id: str, principal: Principal, service: Service, body: ConversationRename
) -> ConversationOut:
    return conversation_out(
        service.rename_conversation(principal, _uuid(conversation_id), body.title)
    )


@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_conversation(
    conversation_id: str, principal: Principal, service: Service, files: OptionalFiles
) -> Response:
    chat = _uuid(conversation_id)
    service.delete_conversation(principal, chat, files.eraser(principal, chat) if files else None)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/conversations/{conversation_id}/messages",
    response_model=MessageOut,
    status_code=status.HTTP_201_CREATED,
)
def add_message(
    conversation_id: str, principal: Principal, service: Service, body: MessageCreate
) -> MessageOut:
    return message_out(service.add_message(principal, _uuid(conversation_id), body))


@router.get("/conversations/{conversation_id}/messages", response_model=list[MessageOut])
def list_messages(
    conversation_id: str,
    principal: Principal,
    service: Service,
    files: OptionalFiles,
    limit: Limit = 50,
    before_seq: Annotated[int | None, Query(ge=1)] = None,
) -> list[MessageOut]:
    rows = service.messages(principal, _uuid(conversation_id), limit, before_seq)
    attached = files.attachments_of(principal, _uuid(conversation_id)) if files else {}
    return [
        message_out(m).model_copy(
            update={"attachments": [file_out(f) for f in attached.get(m.id, [])]}
        )
        for m in rows
    ]


@router.put("/conversations/{conversation_id}/summary", response_model=SummaryOut)
def put_summary(
    conversation_id: str, principal: Principal, service: Service, body: SummaryCreate
) -> SummaryOut:
    return summary_out(service.put_summary(principal, _uuid(conversation_id), body))


@router.get("/conversations/{conversation_id}/summary", response_model=SummaryOut)
def read_summary(conversation_id: str, principal: Principal, service: Service) -> SummaryOut:
    return summary_out(service.get_summary(principal, _uuid(conversation_id)))


# ---------------------------------------------------------------------- context


@router.post("/context", response_model=ContextBundle)
def retrieve_context(principal: Principal, service: Service, body: ContextRequest) -> ContextBundle:
    return service.context(principal, body)
