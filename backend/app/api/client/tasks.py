"""Task routes under ``/api/v1/client/tenants/{tenant_id}``. Guarded like every client route; the
service decides who may see or change what. There are no worker routes: claiming and finishing work
is a service call, because no worker principal exists yet (see ``app.tasks.service``)."""

import hashlib
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel

from app.agents.repository import AgentRepository
from app.api.client.agents import get_agent_repository
from app.api.client.connectors import (
    get_connection_service,
    get_connector_repository,
    get_tool_executor,
    get_tool_registry,
)
from app.api.client.memory import get_memory_repository, get_memory_service
from app.api.client.skills import get_skill_repository
from app.api.deps import no_store, parse_tenant_id, require
from app.connectors.executor import ToolExecutor
from app.continuity.models import Handover, HandoverOut, HandoverState
from app.continuity.repository import HandoverRepository
from app.continuity.service import HandoverService
from app.core.security.contracts import Permission, TenantNotFoundError, TenantPrincipal
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.knowledge.repository import KnowledgeRepository
from app.knowledge.retrieval import ContextBuilder
from app.memory.repository import MemoryRepository
from app.memory.service import MemoryService
from app.sandbox.screen_view import ScreenClient, ScreenUnavailable
from app.skills.errors import ConflictError
from app.skills.repository import SkillRepository
from app.tasks.evidence import KEEP_DAYS, Evidence
from app.tasks.models import (
    ApprovalDecision,
    ApprovalOut,
    ApprovalStatus,
    ControlAction,
    ControlOut,
    DelegateCreate,
    EventOut,
    StepOut,
    Task,
    TaskAssign,
    TaskCancel,
    TaskContext,
    TaskCreate,
    TaskOut,
    TaskStatus,
)
from app.tasks.progress import TaskProgress, TaskResult
from app.tasks.repository import TaskRepository
from app.tasks.service import TaskService, approval_out, event_out, step_out, task_out

router = APIRouter(
    prefix="/api/v1/client/tenants/{tenant_id}",
    tags=["tasks"],
    dependencies=[Depends(no_store)],
)

Principal = Annotated[TenantPrincipal, Depends(require(Permission.TENANT_READ))]
Limit = Annotated[int, Query(ge=1, le=200)]


def get_task_repository(request: Request) -> TaskRepository:
    """The repository ``create_app(tasks=...)`` installed; with none, 503 (no fallback)."""
    installed: TaskRepository | None = getattr(request.app.state, "task_repository", None)
    if installed is None:
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
    return installed


def get_screen_client(request: Request) -> ScreenClient | None:
    """How a waiting screen can be seen; None when this deployment has no screen view (S4-T17)."""
    installed: ScreenClient | None = getattr(request.app.state, "screen_client", None)
    return installed


def get_task_service(
    request: Request,
    repository: Annotated[TaskRepository, Depends(get_task_repository)],
    agents: Annotated[AgentRepository, Depends(get_agent_repository)],
    skills: Annotated[SkillRepository, Depends(get_skill_repository)],
    memory: Annotated[MemoryService, Depends(get_memory_service)],
    memories: Annotated[MemoryRepository, Depends(get_memory_repository)],
    screens: Annotated[ScreenClient | None, Depends(get_screen_client)],
) -> TaskService:
    knowledge: KnowledgeRepository | None = getattr(request.app.state, "knowledge_repository", None)
    notes: HandoverRepository | None = getattr(request.app.state, "handover_repository", None)
    context = (
        ContextBuilder(memories, knowledge, repository, handovers=notes)
        if knowledge is not None
        else None
    )
    return TaskService(
        repository, agents, skills, memory, context, screen_review=screens is not None
    )


def get_handover_service(
    request: Request, tasks: Annotated[TaskRepository, Depends(get_task_repository)]
) -> HandoverService:
    notes: HandoverRepository | None = getattr(request.app.state, "handover_repository", None)
    if notes is None:
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
    return HandoverService(notes, tasks)


Service = Annotated[TaskService, Depends(get_task_service)]
Handovers = Annotated[HandoverService, Depends(get_handover_service)]


def _uuid(raw: str) -> UUID:
    """A malformed id is a 404 like an unknown one (``parse_tenant_id`` is the strict parser)."""
    return parse_tenant_id(raw)


@router.post("/tasks", response_model=TaskOut, status_code=status.HTTP_201_CREATED)
def create_task(principal: Principal, service: Service, body: TaskCreate) -> TaskOut:
    return task_out(service.create(principal, body))


@router.get("/tasks", response_model=list[TaskOut])
def list_tasks(
    principal: Principal,
    service: Service,
    task_status: Annotated[list[TaskStatus] | None, Query(alias="status")] = None,
    agent_id: UUID | None = None,
    parent_task_id: UUID | None = None,
    limit: Limit = 50,
    customer_only: bool = False,
    q: Annotated[str, Query(max_length=200, pattern="^[^\\x00]*$")] = "",
    before: UUID | None = None,
) -> list[TaskOut]:
    """Newest first. ``before`` (the last id of a page) gives the next older page."""
    rows = service.list_tasks(
        principal,
        statuses=task_status or (),
        agent_id=agent_id,
        parent_task_id=parent_task_id,
        limit=limit,
        customer_only=customer_only,
        search=q.strip(),
        before=before,
    )
    return [task_out(t) for t in rows]


@router.get("/tasks/{task_id}", response_model=TaskOut)
def read_task(task_id: str, principal: Principal, service: Service) -> TaskOut:
    return task_out(service.get(principal, _uuid(task_id)))


@router.get("/tasks/{task_id}/screen", response_class=Response)
def task_screen(
    task_id: str,
    principal: Principal,
    service: Service,
    screens: Annotated[ScreenClient | None, Depends(get_screen_client)],
) -> Response:
    """What is on the desktop of a running or paused task now, for the owners and members of its
    workspace (S7-T03). Never stored."""
    task = service.watched(principal, _uuid(task_id))
    if screens is None:
        raise HTTPException(404, "screen_view_off")
    assert task.agent_id is not None  # noqa: S101 - a running task has its agent
    try:
        return _png(
            screens.live(tenant=principal.tenant.tenant_id, agent=task.agent_id, task=task.id)
        )
    except ScreenUnavailable as refused:
        raise _no_screen(refused) from None


Screens = Annotated[ScreenClient | None, Depends(get_screen_client)]


def get_evidence(request: Request) -> Evidence:
    """The kept pictures; a deployment that keeps none has nothing to show."""
    installed: Evidence | None = getattr(request.app.state, "evidence", None)
    if installed is None:
        raise HTTPException(404, "pictures_off")
    return installed


Kept = Annotated[Evidence, Depends(get_evidence)]


class PictureOut(BaseModel):
    id: UUID
    moment: str
    width: int
    height: int
    taken_at: datetime


class PicturesOut(BaseModel):
    pictures: list[PictureOut]
    missing: int  # taken as well, and no longer kept
    keep_days: int


@router.get("/tasks/{task_id}/pictures", response_model=PicturesOut)
def task_pictures(task_id: str, principal: Principal, service: Service, kept: Kept) -> PicturesOut:
    """The pictures kept of an agent's work, for its workspace's owners and members (S7-T05)."""
    found = kept.pictures(principal, service.get(principal, _uuid(task_id)).id)
    return PicturesOut(
        pictures=[PictureOut.model_validate(p, from_attributes=True) for p in found],
        missing=found[-1].number - len(found) if found else 0,
        keep_days=KEEP_DAYS,
    )


@router.get("/tasks/{task_id}/pictures/{picture_id}", response_class=Response)
def task_picture(
    task_id: str, picture_id: str, principal: Principal, service: Service, kept: Kept
) -> Response:
    picture = kept.image(principal, service.get(principal, _uuid(task_id)).id, _uuid(picture_id))
    if picture is None:
        raise TenantNotFoundError
    return _png(picture)


@router.delete("/tasks/{task_id}/pictures", status_code=204)
def delete_pictures(task_id: str, principal: Principal, service: Service, kept: Kept) -> None:
    """An owner deletes a task's pictures before their time. The history says who did."""
    kept.delete(principal, service.owned(principal, _uuid(task_id)).id)


def _control_out(service: TaskService, principal: TenantPrincipal, task: Task) -> ControlOut:
    paused = task.status is TaskStatus.PAUSED
    return ControlOut(
        status=task.status,
        until=task.available_at if paused else None,
        controller=service.controller(principal, task.id) if paused else None,
    )


@router.get("/tasks/{task_id}/control", response_model=ControlOut)
def read_control(task_id: str, principal: Principal, service: Service) -> ControlOut:
    """Whether the task is paused, until when, and who holds its computer (S7-T06)."""
    return _control_out(service, principal, service.get(principal, _uuid(task_id)))


@router.post("/tasks/{task_id}/pause", status_code=status.HTTP_202_ACCEPTED)
def pause_task(
    task_id: str, principal: Principal, service: Service, screens: Screens
) -> dict[str, str]:
    """Ask the agent to stop after the action under way (S7-T07). The task is ``paused`` once the
    worker has let go of it."""
    task = service.pausable(principal, _uuid(task_id))
    if screens is None:
        raise HTTPException(404, "screen_view_off")
    assert task.agent_id is not None  # noqa: S101 - a running task has its agent
    try:
        screens.pause(
            tenant=principal.tenant.tenant_id, agent=task.agent_id, task=task.id,
            by=principal.user_id,
        )  # fmt: skip
    except ScreenUnavailable as refused:
        raise _no_screen(refused) from None
    return {"status": "pausing"}


@router.post("/tasks/{task_id}/resume", response_model=ControlOut)
def resume_task(task_id: str, principal: Principal, service: Service) -> ControlOut:
    """The agent goes on; whoever used its computer gives it back with this."""
    return _control_out(service, principal, service.resume(principal, _uuid(task_id)))


@router.post("/tasks/{task_id}/control", response_model=ControlOut)
def take_control(
    task_id: str, principal: Principal, service: Service, screens: Screens
) -> ControlOut:
    """An owner takes the computer of a paused task (S7-T06)."""
    if screens is None:
        raise HTTPException(404, "screen_view_off")
    service.take_control(principal, _uuid(task_id))
    return _control_out(service, principal, service.get(principal, _uuid(task_id)))


@router.post("/tasks/{task_id}/control/action", response_class=Response)
def control_action(
    task_id: str, principal: Principal, service: Service, screens: Screens, body: ControlAction
) -> Response:
    """One action of the owner who holds the computer, recorded first; the answer is the screen
    after it. Neither the text nor the picture is stored."""
    if screens is None:
        raise HTTPException(404, "screen_view_off")
    task = service.record_control(principal, _uuid(task_id), **body.recorded())
    assert task.agent_id is not None  # noqa: S101 - a paused task has its agent
    try:
        return _png(
            screens.act(
                tenant=principal.tenant.tenant_id,
                agent=task.agent_id,
                task=task.id,
                by=principal.user_id,
                action=body.command(),
            )  # fmt: skip
        )
    except ScreenUnavailable as refused:
        raise _no_screen(refused) from None


def get_executor_if_available(request: Request) -> ToolExecutor | None:
    """The tool executor when connectors, agents and skills are installed, else None (assigning a
    task must not need them)."""
    try:
        repository = get_connector_repository(request)
        agents = get_agent_repository(request)
        skills = get_skill_repository(request)
    except InfrastructureUnavailableError:
        return None
    registry = get_tool_registry(request)
    connections = get_connection_service(repository, registry, agents, request)
    return get_tool_executor(repository, registry, connections, agents, skills, request)


@router.post("/tasks/{task_id}/assign", response_model=TaskOut)
def assign_task(
    task_id: str,
    principal: Principal,
    service: Service,
    body: TaskAssign,
    request: Request,
    executor: Annotated[ToolExecutor | None, Depends(get_executor_if_available)],
) -> TaskOut:
    task = service.get(principal, _uuid(task_id))
    intended = task.input.get("intended_agent_id")
    if intended is not None and intended != str(body.agent_id):
        # made for one agent, it goes to another only if that agent is assigned to the task's
        # channel AND has a live grant for its tools. What cannot be checked is refused.
        inbound = task.input.get("inbound")
        channel = inbound.get("channel_id") if isinstance(inbound, dict) else None
        if channel is not None:
            channels = getattr(request.app.state, "channel_repository", None)
            try:
                assigned = (
                    {
                        a.agent_id
                        for a in channels.list_assignments(principal, channel_id=UUID(channel))
                    }
                    if channels is not None
                    else set()
                )
            except (ValueError, TypeError):
                assigned = set()
            if body.agent_id not in assigned:
                raise ConflictError
        if task.tool_scope:
            usable = (
                {a.tool_id for a in executor.agent_tools(principal, body.agent_id) if a.available}
                if executor is not None
                else set()
            )
            if not set(task.tool_scope) <= usable:
                raise ConflictError
    return task_out(service.assign(principal, _uuid(task_id), body))


@router.post("/tasks/{task_id}/cancel", response_model=TaskOut)
def cancel_task(
    task_id: str, principal: Principal, service: Service, body: TaskCancel | None = None
) -> TaskOut:
    return task_out(service.cancel(principal, _uuid(task_id), body or TaskCancel()))


@router.post(
    "/tasks/{task_id}/delegate", response_model=TaskOut, status_code=status.HTTP_201_CREATED
)
def delegate_task(
    task_id: str, principal: Principal, service: Service, body: DelegateCreate
) -> TaskOut:
    return task_out(service.delegate(principal, _uuid(task_id), body))


@router.get("/tasks/{task_id}/steps", response_model=list[StepOut])
def list_steps(task_id: str, principal: Principal, service: Service) -> list[StepOut]:
    return [step_out(s) for s in service.steps(principal, _uuid(task_id))]


@router.get("/tasks/{task_id}/progress", response_model=TaskProgress)
def task_progress(task_id: str, principal: Principal, service: Service) -> TaskProgress:
    return service.progress(principal, _uuid(task_id))


@router.get("/tasks/{task_id}/result", response_model=TaskResult)
def task_result(task_id: str, principal: Principal, service: Service) -> TaskResult:
    return service.result(principal, _uuid(task_id))


@router.get("/tasks/{task_id}/events", response_model=list[EventOut])
def list_events(
    task_id: str,
    principal: Principal,
    service: Service,
    after_seq: Annotated[int, Query(ge=0)] = 0,
    limit: Limit = 100,
) -> list[EventOut]:
    rows = service.events(principal, _uuid(task_id), after_seq=after_seq, limit=limit)
    return [event_out(e) for e in rows]


@router.get("/tasks/{task_id}/context", response_model=TaskContext)
def task_context(task_id: str, principal: Principal, service: Service) -> TaskContext:
    return service.resolve(principal, _uuid(task_id))


# ---------------------------------------------------------------------- approvals (PIB-5)


@router.get("/approvals", response_model=list[ApprovalOut])
def list_approvals(
    principal: Principal,
    service: Service,
    approval_status: Annotated[ApprovalStatus | None, Query(alias="status")] = None,
    task_id: UUID | None = None,
    limit: Limit = 50,
) -> list[ApprovalOut]:
    rows = service.list_approvals(principal, status=approval_status, task_id=task_id, limit=limit)
    return [approval_out(a) for a in rows]


@router.get("/approvals/{approval_id}", response_model=ApprovalOut)
def read_approval(approval_id: str, principal: Principal, service: Service) -> ApprovalOut:
    return approval_out(service.get_approval(principal, _uuid(approval_id)))


@router.get("/approvals/{approval_id}/screen", response_class=Response)
def approval_screen(
    approval_id: str,
    principal: Principal,
    service: Service,
    screens: Annotated[ScreenClient | None, Depends(get_screen_client)],
) -> Response:
    """The screen a waiting click or text applies to, for the owner who decides (S4-T17). Shown only
    while it is exactly the screen the approval is bound to; never stored."""
    approval = service.waiting_screen(principal, _uuid(approval_id))
    if screens is None:
        raise HTTPException(503, "screen_unavailable")
    try:
        picture = screens.picture(
            tenant=principal.tenant.tenant_id,
            agent=approval.agent_id,
            task=approval.task_id,
            session=approval.payload["session"],
        )
    except ScreenUnavailable as refused:
        raise _no_screen(refused) from None
    if hashlib.sha256(picture).hexdigest() != approval.payload["screen"]["sha256"]:
        raise HTTPException(409, "screen_changed")
    return _png(picture)


def _no_screen(refused: ScreenUnavailable) -> HTTPException:
    status_code = {
        "session_lost": 410,
        "too_soon": 429,
        "too_many_paused": 409,
        # what the computer refuses to anyone (see ``app.sandbox.browser_driver``)
        "password_field_refused": 422,
        "no_text_field": 422,
        "outside_screen": 422,
        "redirect_outside_policy": 422,
    }.get(refused.code, 503)
    return HTTPException(status_code, refused.code)


def _png(picture: bytes) -> Response:
    return Response(
        content=picture,
        media_type="image/png",
        # a returned Response skips the router's no_store
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.post("/approvals/{approval_id}/approve", response_model=ApprovalOut)
def approve(
    approval_id: str, principal: Principal, service: Service, body: ApprovalDecision
) -> ApprovalOut:
    return approval_out(service.approve(principal, _uuid(approval_id), body, from_inbox=True))


@router.post("/approvals/{approval_id}/reject", response_model=ApprovalOut)
def reject(
    approval_id: str, principal: Principal, service: Service, body: ApprovalDecision
) -> ApprovalOut:
    return approval_out(service.reject(principal, _uuid(approval_id), body))


@router.post("/approvals/{approval_id}/revoke", response_model=ApprovalOut)
def revoke(approval_id: str, principal: Principal, service: Service) -> ApprovalOut:
    return approval_out(service.revoke_approval(principal, _uuid(approval_id)))


def _handover_out(note: Handover) -> HandoverOut:
    return HandoverOut.model_validate(note.model_dump(exclude={"tenant_id", "created_by"}))


@router.get("/tasks/{task_id}/handover", response_model=HandoverOut)
def read_handover(task_id: str, principal: Principal, service: Handovers) -> HandoverOut:
    """The newest checkpoint: a working record (never verified); the task's own records stay the
    source of truth."""
    return _handover_out(service.latest(principal, _uuid(task_id)))


@router.post(
    "/tasks/{task_id}/handover", response_model=HandoverOut, status_code=status.HTTP_201_CREATED
)
def record_handover(
    task_id: str, principal: Principal, service: Handovers, body: HandoverState
) -> HandoverOut:
    return _handover_out(service.record(principal, _uuid(task_id), body))
