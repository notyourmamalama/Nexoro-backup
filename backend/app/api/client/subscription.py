"""``GET /api/v1/client/tenants/{tenant_id}/subscription``: an owner sees whether a payment is
overdue and when the access ends (S8-T01). Nothing here changes a plan."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from app.admin.grace import PostgresGrace
from app.api.deps import no_store, require
from app.core.security.contracts import (
    Permission,
    PermissionDeniedError,
    TenantPrincipal,
    TenantRole,
)

router = APIRouter(
    prefix="/api/v1/client/tenants/{tenant_id}",
    tags=["client"],
    dependencies=[Depends(no_store)],
)


class SubscriptionState(BaseModel):
    state: str | None  # none: no plan was ever set for this client
    grace_until: datetime | None


@router.get("/subscription", response_model=SubscriptionState)
def read_subscription(
    principal: Annotated[TenantPrincipal, Depends(require(Permission.TENANT_READ))],
    request: Request,
) -> SubscriptionState:
    if principal.tenant.role is not TenantRole.OWNER:
        raise PermissionDeniedError
    kept: PostgresGrace | None = request.app.state.grace
    state, until = (kept.state(principal) if kept is not None else None) or (None, None)
    return SubscriptionState(state=state, grace_until=until)
