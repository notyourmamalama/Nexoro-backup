"""Conversational turns and the conversation event feed under
``/api/v1/client/tenants/{tenant_id}``. Guarded like every client route; the service decides
who may see or change what."""

from collections.abc import Mapping
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response, status

from app.api.client.memory import OptionalFiles, get_memory_service
from app.api.client.tasks import get_task_service
from app.api.deps import no_store, parse_tenant_id, require
from app.core.security.contracts import Permission, TenantPrincipal
from app.memory.models import ConversationEventOut, TurnCreate, TurnOut
from app.memory.service import MemoryService, event_out
from app.memory.turns import TurnService
from app.tasks.service import TaskService

router = APIRouter(
    prefix="/api/v1/client/tenants/{tenant_id}",
    tags=["conversations"],
    dependencies=[Depends(no_store)],
)

Principal = Annotated[TenantPrincipal, Depends(require(Permission.TENANT_READ))]
AfterSeq = Annotated[int, Query(ge=0)]
EventLimit = Annotated[int, Query(ge=1, le=500)]


def get_turn_service(
    memory: Annotated[MemoryService, Depends(get_memory_service)],
    tasks: Annotated[TaskService, Depends(get_task_service)],
    files: OptionalFiles,
) -> TurnService:
    return TurnService(memory, tasks, files)


Service = Annotated[TurnService, Depends(get_turn_service)]


@router.post(
    "/conversations/{conversation_id}/turns",
    response_model=TurnOut,
    status_code=status.HTTP_201_CREATED,
)
def send_turn(
    conversation_id: str,
    request: Request,
    response: Response,
    principal: Principal,
    service: Service,
    body: TurnCreate,
) -> TurnOut:
    aliases: Mapping[str, str] | None = getattr(request.app.state, "tier_aliases", None)
    turn = service.send_turn(principal, parse_tenant_id(conversation_id), body, aliases)
    if turn.replayed:
        response.status_code = status.HTTP_200_OK
    return turn


@router.get("/conversations/{conversation_id}/events", response_model=list[ConversationEventOut])
def conversation_events(
    conversation_id: str,
    principal: Principal,
    service: Service,
    after_seq: AfterSeq = 0,
    limit: EventLimit = 100,
) -> list[ConversationEventOut]:
    rows = service.events(principal, parse_tenant_id(conversation_id), after_seq, limit)
    return [event_out(e) for e in rows]


@router.get("/events", response_model=list[ConversationEventOut])
def tenant_events(
    principal: Principal, service: Service, after_seq: AfterSeq = 0, limit: EventLimit = 100
) -> list[ConversationEventOut]:
    return [event_out(e) for e in service.events(principal, None, after_seq, limit)]
