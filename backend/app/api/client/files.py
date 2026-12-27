# ruff: noqa: E501 - long lines are prose and SQL text
"""File routes under ``/api/v1/client/tenants/{tenant_id}``: upload, status, list and download.

The upload body is the raw file (``Content-Type`` is the declared type, ``?filename=`` its name), so the
route needs no multipart parser. The size limit is enforced while the body streams in, before anything
is stored; extraction never happens here (the worker does it). Downloads go only through
``/files/{id}/content``: authenticated, tenant-scoped, ``attachment`` and ``nosniff``; a client never
sees a storage key or a path.
"""

from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from starlette.concurrency import run_in_threadpool

from app.api.client.memory import get_memory_service  # noqa: I001
from app.api.deps import no_store, parse_tenant_id, require, require_uploads
from app.core.security.contracts import Permission, TenantPrincipal
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.files.models import FileOut, file_out
from app.files.service import FileService, FileSettings
from app.files.validate import UploadRefusedError
from app.memory.service import MemoryService

router = APIRouter(
    prefix="/api/v1/client/tenants/{tenant_id}",
    tags=["files"],
    dependencies=[Depends(no_store)],
)

Principal = Annotated[TenantPrincipal, Depends(require(Permission.TENANT_READ))]


def get_file_service(
    request: Request, memory: Annotated[MemoryService, Depends(get_memory_service)]
) -> FileService:
    repository = getattr(request.app.state, "file_repository", None)
    storage = getattr(request.app.state, "file_storage", None)
    if repository is None or storage is None:
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
    settings: FileSettings | None = getattr(request.app.state, "file_settings", None)
    return FileService(repository, storage, memory, settings)


Service = Annotated[FileService, Depends(get_file_service)]


def _refuse(error: UploadRefusedError) -> HTTPException:
    return HTTPException(status_code=error.status, detail=error.code)


async def _body(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > limit:
        raise HTTPException(status_code=413, detail="file_too_large")
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise HTTPException(status_code=413, detail="file_too_large")
        chunks.append(chunk)
    return b"".join(chunks)


@router.post(
    "/conversations/{conversation_id}/files",
    response_model=FileOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_uploads)],
)
async def upload_file(
    conversation_id: str,
    request: Request,
    principal: Principal,
    service: Service,
    filename: Annotated[str, Query(min_length=1, max_length=300)],
) -> FileOut:
    data = await _body(request, service.settings.max_bytes)
    try:
        record = await run_in_threadpool(
            service.upload,
            principal,
            parse_tenant_id(conversation_id),
            filename,
            request.headers.get("content-type", ""),
            data,
        )
    except UploadRefusedError as error:
        raise _refuse(error) from None
    return file_out(record)


@router.get("/uploads")
def uploads_allowed(request: Request, _: Principal) -> dict[str, bool]:
    """Whether the chat may offer to attach a file. The upload itself is checked again."""
    state = request.app.state
    return {"allowed": state.uploads_allowed and state.file_storage is not None}


@router.get("/conversations/{conversation_id}/files", response_model=list[FileOut])
def list_files(conversation_id: str, principal: Principal, service: Service) -> list[FileOut]:
    return [
        file_out(f) for f in service.for_conversation(principal, parse_tenant_id(conversation_id))
    ]


@router.get("/files/{file_id}", response_model=FileOut)
def read_file(file_id: str, principal: Principal, service: Service) -> FileOut:
    return file_out(service.get(principal, parse_tenant_id(file_id)))


@router.delete("/files/{file_id}", response_model=FileOut)
def remove_file(file_id: str, principal: Principal, service: Service) -> FileOut:
    try:
        return file_out(service.remove(principal, parse_tenant_id(file_id)))
    except UploadRefusedError as error:
        raise _refuse(error) from None


@router.get("/files/{file_id}/content")
def download_file(file_id: str, principal: Principal, service: Service) -> Response:
    record, data = service.content(principal, parse_tenant_id(file_id))
    name = record.original_filename
    ascii_name = "".join(c if c.isascii() and c.isalnum() or c in "._- " else "_" for c in name)
    return Response(
        content=data,
        media_type=record.mime_type,
        headers={
            "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",  # a returned Response skips the router's no_store
            "Content-Length": str(len(data)),
        },
    )
