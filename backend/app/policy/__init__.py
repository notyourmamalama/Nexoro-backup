"""Role to permission policy (AUTH-C5). Code, not data: reviewed and versioned like any change.

Every role is listed explicitly. Anything not listed (an unknown role, an unknown permission, a
role missing from a registry) is denied. Phase 2 has one permission, ``tenant.read``; later phases
extend ``Permission`` and this table together.
"""

from collections.abc import Mapping
from types import MappingProxyType

from app.core.security.contracts import Permission, TenantRole

ROLE_PERMISSIONS: Mapping[TenantRole, frozenset[Permission]] = MappingProxyType(
    {
        TenantRole.OWNER: frozenset({Permission.TENANT_READ}),
        TenantRole.MEMBER: frozenset({Permission.TENANT_READ}),
        TenantRole.VIEWER: frozenset({Permission.TENANT_READ}),
    }
)


def is_permitted(
    role: TenantRole,
    permission: Permission,
    registry: Mapping[TenantRole, frozenset[Permission]] = ROLE_PERMISSIONS,
) -> bool:
    """True only if ``registry`` explicitly grants ``permission`` to ``role``. Default is deny."""
    granted = registry.get(role)
    if granted is None:
        return False
    return permission in granted
