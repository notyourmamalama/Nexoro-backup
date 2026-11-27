"""Test doubles for service identities: in-memory user and membership directories."""

from uuid import UUID

from app.core.security.contracts import TenantRole, TenantScope, UserRecord
from app.core.security.service_identity import (
    ServiceIdentities,
    ServicePrincipal,
    ServiceTarget,
)

SERVICE_A = UUID("00000000-0000-4000-8000-0000000005a1")
SERVICE_B = UUID("00000000-0000-4000-8000-0000000005b1")


class Users:
    def __init__(self) -> None:
        self.records: dict[UUID, UserRecord] = {}

    def add(self, user: UUID, *, active: bool = True, admin: bool = False) -> None:
        self.records[user] = UserRecord(user_id=user, is_active=active, is_platform_admin=admin)

    def get_active(self, user_id: UUID) -> UserRecord | None:
        found = self.records.get(user_id)
        return found if found is not None and found.is_active else None


class Memberships:
    def __init__(self) -> None:
        self.rows: dict[tuple[UUID, UUID], TenantRole] = {}

    def add(self, user: UUID, tenant: UUID, role: TenantRole) -> None:
        self.rows[(user, tenant)] = role

    def resolve(self, user_id: UUID, tenant_id: UUID) -> TenantScope | None:
        role = self.rows.get((user_id, tenant_id))
        return TenantScope(tenant_id, role) if role is not None else None

    def list_active(self, user_id: UUID) -> list[TenantScope]:
        return [TenantScope(t, r) for (u, t), r in self.rows.items() if u == user_id]


class Directory:
    """Users and memberships plus a ready ``ServiceIdentities`` over explicit targets."""

    def __init__(self) -> None:
        self.users = Users()
        self.memberships = Memberships()

    def identities(
        self, targets: list[ServiceTarget], forbidden: frozenset[UUID] = frozenset()
    ) -> ServiceIdentities:
        return ServiceIdentities(targets, self.users, self.memberships, forbidden)

    def service(
        self, tenant: UUID, user: UUID, role: TenantRole = TenantRole.VIEWER
    ) -> ServicePrincipal:
        self.users.add(user)
        self.memberships.add(user, tenant, role)
        resolved = self.identities([ServiceTarget(tenant, user)]).resolve(tenant)
        assert resolved is not None
        return resolved
