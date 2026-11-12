"""Response models of the three Phase 2 identity endpoints. FROZEN (see docs/PHASE2_CONTRACT.md).

Example payloads live in ``contracts/phase2/``; tests keep both in step. Nothing here may carry a
token, claim, key id, email, display name, ``is_active``, other users or other tenants.
"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.core.security.contracts import TenantRole


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class MembershipOut(_Frozen):
    tenant_id: UUID
    role: TenantRole


class MeResponse(_Frozen):
    """GET /api/v1/me: the caller's own identity and own active memberships only."""

    user_id: UUID
    is_platform_admin: bool
    memberships: list[MembershipOut]


class TenantMeResponse(_Frozen):
    """GET /api/v1/client/tenants/{tenant_id}/me: the tenant comes from the verified membership."""

    user_id: UUID
    tenant_id: UUID
    role: TenantRole


class AdminMeResponse(_Frozen):
    """GET /api/v1/admin/me: platform administrators only."""

    user_id: UUID
    is_platform_admin: Literal[True]
