"""Usage routes under ``/api/v1/client/tenants/{tenant_id}``: read-only. Owners and members only.
Usage is written by the runner and the tool executor, never through the API, so a caller cannot
attribute consumption to anyone. Costs appear per currency and basis (actual or estimated); an
unknown cost is reported as ``unpriced_records``, never as zero."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from app.api.client.tasks import get_task_repository
from app.api.deps import no_store, require
from app.core.security.contracts import Permission, TenantPrincipal
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.tasks.repository import TaskRepository
from app.usage.models import (
    GROUPS,
    Category,
    SummaryRow,
    UsageFilter,
    UsageRecordOut,
)
from app.usage.repository import UsageRepository
from app.usage.service import UsageService

router = APIRouter(
    prefix="/api/v1/client/tenants/{tenant_id}",
    tags=["usage"],
    dependencies=[Depends(no_store)],
)

Principal = Annotated[TenantPrincipal, Depends(require(Permission.TENANT_READ))]


def get_usage_repository(request: Request) -> UsageRepository:
    """The repository ``create_app(usage=...)`` installed; with none, 503 (no fallback)."""
    installed: UsageRepository | None = getattr(request.app.state, "usage_repository", None)
    if installed is None:
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
    return installed


def get_usage_service(
    repository: Annotated[UsageRepository, Depends(get_usage_repository)],
    tasks: Annotated[TaskRepository, Depends(get_task_repository)],
) -> UsageService:
    return UsageService(repository, tasks)


Service = Annotated[UsageService, Depends(get_usage_service)]


def _filter(
    task_id: UUID | None,
    agent_id: UUID | None,
    agent_version: int | None,
    category: Category | None,
    provider: str | None,
    since: datetime | None,
    until: datetime | None,
    limit: int = 100,
) -> UsageFilter:
    for moment in (since, until):
        if moment is not None and moment.tzinfo is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Invalid time")
    return UsageFilter(
        task_id=task_id, agent_id=agent_id, agent_version=agent_version, category=category,
        provider=provider, since=since, until=until, limit=limit,
    )  # fmt: skip


@router.get("/usage/records", response_model=list[UsageRecordOut])
def list_usage(
    principal: Principal,
    service: Service,
    task_id: UUID | None = None,
    agent_id: UUID | None = None,
    agent_version: Annotated[int | None, Query(ge=1)] = None,
    category: Category | None = None,
    provider: Annotated[str | None, Query(max_length=100)] = None,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[UsageRecordOut]:
    flt = _filter(task_id, agent_id, agent_version, category, provider, since, until, limit)
    rows = service.list_records(principal, flt)
    return [
        UsageRecordOut.model_validate(
            r.model_dump(exclude={"tenant_id", "created_by", "idempotency_key"})
        )
        for r in rows
    ]


@router.get("/usage/summary", response_model=list[SummaryRow])
def usage_summary(
    principal: Principal,
    service: Service,
    group_by: Annotated[list[str] | None, Query()] = None,
    task_id: UUID | None = None,
    agent_id: UUID | None = None,
    agent_version: Annotated[int | None, Query(ge=1)] = None,
    category: Category | None = None,
    provider: Annotated[str | None, Query(max_length=100)] = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> list[SummaryRow]:
    groups = tuple(group_by or ())
    if any(g not in GROUPS for g in groups) or len(set(groups)) != len(groups):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Invalid grouping")
    flt = _filter(task_id, agent_id, agent_version, category, provider, since, until)
    return service.summary(principal, flt, groups)
