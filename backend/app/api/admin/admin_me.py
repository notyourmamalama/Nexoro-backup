"""``GET /api/v1/admin/me``: platform administrators only."""

from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.deps import no_store, require_platform_admin
from app.core.security.contracts import AdminPrincipal
from app.schemas.identity import AdminMeResponse

router = APIRouter(
    prefix="/api/v1/admin",
    tags=["admin"],
    dependencies=[Depends(no_store), Depends(require_platform_admin)],
)


@router.get("/me", response_model=AdminMeResponse)
def read_admin_me(
    principal: Annotated[AdminPrincipal, Depends(require_platform_admin)],
) -> AdminMeResponse:
    return AdminMeResponse(user_id=principal.user_id, is_platform_admin=True)
