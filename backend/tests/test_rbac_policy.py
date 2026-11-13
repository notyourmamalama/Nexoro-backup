"""Role to permission policy (AUTH-C5): every role explicit, unknown anything denies."""

from typing import cast

import pytest

from app.core.security.contracts import Permission, TenantRole
from app.policy import ROLE_PERMISSIONS, is_permitted
from tests.rbac_support import extra_permission, second_registry


def test_role_permissions_lists_every_role_explicitly() -> None:
    assert set(ROLE_PERMISSIONS) == set(TenantRole)


def test_role_permissions_only_grant_registered_permissions() -> None:
    for granted in ROLE_PERMISSIONS.values():
        assert granted <= set(Permission)


@pytest.mark.parametrize("role", list(TenantRole))
def test_every_role_holds_tenant_read_and_nothing_else(role: TenantRole) -> None:
    assert ROLE_PERMISSIONS[role] == frozenset({Permission.TENANT_READ})
    assert is_permitted(role, Permission.TENANT_READ)


def test_role_permissions_cannot_be_modified_at_runtime() -> None:
    mutable = cast(dict[TenantRole, frozenset[Permission]], ROLE_PERMISSIONS)
    with pytest.raises(TypeError):
        mutable[TenantRole.VIEWER] = frozenset()


def test_unknown_role_is_denied() -> None:
    assert not is_permitted(cast(TenantRole, "superadmin"), Permission.TENANT_READ)
    assert not is_permitted(cast(TenantRole, None), Permission.TENANT_READ)


def test_unknown_permission_is_denied() -> None:
    assert not is_permitted(TenantRole.OWNER, extra_permission())
    assert not is_permitted(TenantRole.OWNER, cast(Permission, "anything.else"))


def test_role_missing_from_a_registry_is_denied() -> None:
    registry = {TenantRole.OWNER: frozenset({Permission.TENANT_READ})}
    assert is_permitted(TenantRole.OWNER, Permission.TENANT_READ, registry)
    assert not is_permitted(TenantRole.MEMBER, Permission.TENANT_READ, registry)


def test_second_registry_distinguishes_roles() -> None:
    registry = second_registry()
    assert is_permitted(TenantRole.OWNER, extra_permission(), registry)
    assert is_permitted(TenantRole.MEMBER, extra_permission(), registry)
    assert not is_permitted(TenantRole.VIEWER, extra_permission(), registry)
