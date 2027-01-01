"""``/api/v1/client/tenants/{tenant_id}/profile``: the workspace's name, read by every member and
changed by its owner. ``/me`` is a frozen contract, so the name has its own address."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict

from app.api.deps import no_store, require
from app.core.security.contracts import Permission, TenantPrincipal
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.workspace_names import WorkspaceName, WorkspaceNames

router = APIRouter(
    prefix="/api/v1/client/tenants/{tenant_id}",
    tags=["client"],
    dependencies=[Depends(no_store)],
)


class Profile(BaseModel):
    name: str | None  # None: nobody has given it a name yet


class RenameRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: WorkspaceName


def get_workspace_names(request: Request) -> WorkspaceNames:
    installed: WorkspaceNames | None = getattr(request.app.state, "workspace_names", None)
    if installed is None:
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
    return installed


@router.get("/profile", response_model=Profile)
def read_profile(
    principal: Annotated[TenantPrincipal, Depends(require(Permission.TENANT_READ))],
    names: Annotated[WorkspaceNames, Depends(get_workspace_names)],
) -> Profile:
    return Profile(name=names.read(principal))


@router.put("/profile", status_code=204)
def rename_workspace(
    body: RenameRequest,
    principal: Annotated[TenantPrincipal, Depends(require(Permission.TENANT_READ))],
    names: Annotated[WorkspaceNames, Depends(get_workspace_names)],
) -> None:
    """Only the owner (403 for anyone else)."""
    names.rename(principal, body.name)
