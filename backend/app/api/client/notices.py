"""``/api/v1/client/tenants/{tenant_id}/notices``: what the caller has seen of this workspace's
notifications and which kinds they switched off. The store refuses a viewer."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.api.deps import no_store, require
from app.core.security.contracts import Permission, TenantPrincipal
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.notices import Kind, Notices, NoticeState

router = APIRouter(
    prefix="/api/v1/client/tenants/{tenant_id}/notices",
    tags=["client"],
    dependencies=[Depends(no_store)],
)


class ReadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    until: AwareDatetime | None = None
    ids: list[UUID] = Field(default=[], max_length=200)


class ChoiceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    off: list[Kind] = Field(max_length=2)


def get_notices(request: Request) -> Notices:
    installed: Notices | None = getattr(request.app.state, "notices", None)
    if installed is None:
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
    return installed


Member = Annotated[TenantPrincipal, Depends(require(Permission.TENANT_READ))]
Store = Annotated[Notices, Depends(get_notices)]


@router.get("", response_model=NoticeState)
def state(principal: Member, notices: Store) -> NoticeState:
    return notices.state(principal)


@router.post("/read", response_model=NoticeState)
def read(body: ReadRequest, principal: Member, notices: Store) -> NoticeState:
    return notices.read(principal, body.until, body.ids)


@router.put("/choices", response_model=NoticeState)
def choose(body: ChoiceRequest, principal: Member, notices: Store) -> NoticeState:
    return notices.choose(principal, body.off)
