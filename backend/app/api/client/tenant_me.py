"""``GET /api/v1/client/tenants/{tenant_id}/me``: the caller's role in one tenant."""

from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.deps import no_store, require
from app.core.security.contracts import Permission, TenantPrincipal
from app.schemas.identity import TenantMeResponse

router = APIRouter(
    prefix="/api/v1/client/tenants/{tenant_id}",
    tags=["client"],
    dependencies=[Depends(no_store)],
)


@router.get("/me", response_model=TenantMeResponse)
def read_tenant_me(
    principal: Annotated[TenantPrincipal, Depends(require(Permission.TENANT_READ))],
) -> TenantMeResponse:
    # The tenant comes from the verified membership, never from the path or a body.
    return TenantMeResponse(
        user_id=principal.user_id,
        tenant_id=principal.tenant.tenant_id,
        role=principal.tenant.role,
    )
