"""Sandbox audit routes under ``/api/v1/client/tenants/{tenant_id}``: read-only. Owners and members.
Executions are opened and closed by the runner, never through the API."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from app.api.deps import no_store, require
from app.core.security.contracts import Permission, TenantPrincipal
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.sandbox.models import SandboxOut
from app.sandbox.repository import SandboxRepository
from app.sandbox.service import list_executions

router = APIRouter(
    prefix="/api/v1/client/tenants/{tenant_id}",
    tags=["sandbox"],
    dependencies=[Depends(no_store)],
)

Principal = Annotated[TenantPrincipal, Depends(require(Permission.TENANT_READ))]


def get_sandbox_repository(request: Request) -> SandboxRepository:
    """The repository ``create_app(sandbox=...)`` installed; with none, 503 (no fallback)."""
    installed: SandboxRepository | None = getattr(request.app.state, "sandbox_repository", None)
    if installed is None:
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
    return installed


@router.get("/sandbox/executions", response_model=list[SandboxOut])
def sandbox_executions(
    principal: Principal,
    repository: Annotated[SandboxRepository, Depends(get_sandbox_repository)],
    task_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[SandboxOut]:
    rows = list_executions(repository, principal, task_id, limit)
    return [
        SandboxOut.model_validate(r.model_dump(exclude={"tenant_id", "created_by"})) for r in rows
    ]
