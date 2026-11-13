"""``GET /api/v1/me``: the caller's own identity and own active memberships."""

from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.deps import current_user, get_membership_directory, no_store
from app.core.security.contracts import AuthenticatedUser, MembershipDirectory
from app.schemas.identity import MembershipOut, MeResponse

router = APIRouter(prefix="/api/v1", tags=["identity"], dependencies=[Depends(no_store)])


@router.get("/me", response_model=MeResponse)
def read_me(
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    memberships: Annotated[MembershipDirectory, Depends(get_membership_directory)],
) -> MeResponse:
    scopes = memberships.list_active(user.user_id)
    return MeResponse(
        user_id=user.user_id,
        is_platform_admin=user.is_platform_admin,
        memberships=[MembershipOut(tenant_id=s.tenant_id, role=s.role) for s in scopes],
    )
