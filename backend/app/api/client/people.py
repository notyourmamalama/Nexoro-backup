"""``/api/v1/client/tenants/{tenant_id}/people``: the names of the people of a workspace, for every
member. A person changes only their own name."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict

from app.api.deps import no_store, require
from app.core.security.contracts import Permission, TenantPrincipal
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.people import People, PersonName

router = APIRouter(
    prefix="/api/v1/client/tenants/{tenant_id}/people",
    tags=["client"],
    dependencies=[Depends(no_store)],
)


class Names(BaseModel):
    names: dict[str, str]  # by user id; without a name: left out


class NameRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: PersonName


def get_people(request: Request) -> People:
    installed: People | None = getattr(request.app.state, "people", None)
    if installed is None:
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
    return installed


Member = Annotated[TenantPrincipal, Depends(require(Permission.TENANT_READ))]
Store = Annotated[People, Depends(get_people)]


@router.get("", response_model=Names)
def read_names(principal: Member, people: Store) -> Names:
    return Names(names=people.names(principal))


@router.put("/me", status_code=204)
def rename_me(body: NameRequest, principal: Member, people: Store) -> None:
    people.rename_me(principal, body.name)
