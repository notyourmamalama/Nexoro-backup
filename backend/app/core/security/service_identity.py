# ruff: noqa: E501 - prose docstring
"""Non-human service identities, each bound to EXACTLY ONE tenant.

A ``ServicePrincipal`` is what an unattended, signature-verified process (today: inbound webhooks)
acts as. It is deliberately NOT a general principal:

- It wraps a real ``TenantPrincipal`` on the EXISTING signed tenant context, so the database isolates
  its tenant exactly as for any user (row-level security, membership re-checked every transaction;
  revoking the membership or deactivating the user stops it at the next statement).
- It is created only by ``ServiceIdentities.resolve``, after a verified directory lookup: the user is
  active, is not a platform administrator, holds an active membership in THAT tenant, and that
  membership is exactly ``viewer`` (the weakest role, below the dispatcher's ``member`` and every
  managing action in the services). No role grants a service identity anything: services that act
  for it expose narrow, explicitly typed entry points (they accept a ``ServicePrincipal``) and
  nothing else, so it cannot create agents, change permissions, provision channels or send messages.
- There is no global identity. A tenant listed twice, or one service user listed for several
  tenants, would be a cross-tenant identity: every such entry is refused.

What the database does NOT do (honest limit): row-level security isolates the TENANT, not the role,
so inside its own tenant the identity's narrowness is enforced by the typed entry points, not by
SQL privileges. Cross-tenant reach is impossible at the database level either way."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

from app.core.security.contracts import (
    MembershipDirectory,
    TenantPrincipal,
    TenantRole,
    UserDirectory,
)
from app.db.errors import DatabaseConfigError

TARGETS_VARIABLE = "NEXORO_WEBHOOK_TARGETS"  # "tenant:user,tenant:user", strict UUIDs
_TOKEN = object()


@dataclass(frozen=True, slots=True)
class ServiceTarget:
    tenant_id: UUID
    service_user_id: UUID


class ServicePrincipal:
    """A verified service identity of one tenant. Not constructible outside this module."""

    __slots__ = ("_principal",)

    def __init__(self, token: object, principal: TenantPrincipal) -> None:
        if token is not _TOKEN:
            raise TypeError("a ServicePrincipal comes only from ServiceIdentities.resolve")
        self._principal = principal

    @property
    def tenant_id(self) -> UUID:
        return self._principal.tenant.tenant_id

    @property
    def user_id(self) -> UUID:
        return self._principal.user_id

    @property
    def principal(self) -> TenantPrincipal:
        """For repositories that need the signed context. Never hand this to a managing service."""
        return self._principal

    def __repr__(self) -> str:
        return f"<ServicePrincipal tenant={self.tenant_id}>"


def parse_targets(environ: Mapping[str, str]) -> list[ServiceTarget]:
    """``tenant:user,...`` with strict UUIDs; a malformed entry fails the whole list, naming the
    variable and never the value."""
    found: list[ServiceTarget] = []
    for entry in (e.strip() for e in environ.get(TARGETS_VARIABLE, "").split(",") if e.strip()):
        tenant, _, user = entry.partition(":")
        try:
            found.append(ServiceTarget(UUID(tenant), UUID(user)))
        except ValueError:
            raise DatabaseConfigError(f"{TARGETS_VARIABLE} has a malformed entry") from None
    return found


class ServiceIdentities:
    def __init__(
        self,
        targets: Sequence[ServiceTarget],
        users: UserDirectory,
        memberships: MembershipDirectory,
        forbidden_users: frozenset[UUID] = frozenset(),
    ) -> None:
        """``forbidden_users``: ids that may never be a webhook identity (the dispatcher's own)."""
        tenants: dict[UUID, int] = {}
        people: dict[UUID, int] = {}
        for t in targets:
            tenants[t.tenant_id] = tenants.get(t.tenant_id, 0) + 1
            people[t.service_user_id] = people.get(t.service_user_id, 0) + 1
        refused = {k for k, n in tenants.items() if n > 1} | {k for k, n in people.items() if n > 1}
        self._targets = {
            t.tenant_id: t.service_user_id
            for t in targets
            if t.tenant_id not in refused
            and t.service_user_id not in refused
            and t.service_user_id not in forbidden_users
        }
        self._users = users
        self._memberships = memberships

    def tenants(self) -> list[UUID]:
        """The tenants that have a configured (not yet verified) identity, in a stable order."""
        return sorted(self._targets)

    def resolve(self, tenant_id: UUID) -> ServicePrincipal | None:
        """The verified identity for this tenant, or None (always the same answer: no detail)."""
        user_id = self._targets.get(tenant_id)
        if user_id is None:
            return None
        user = self._users.get_active(user_id)
        if user is None or user.is_platform_admin:
            return None
        scope = self._memberships.resolve(user_id, tenant_id)
        if scope is None or scope.tenant_id != tenant_id or scope.role is not TenantRole.VIEWER:
            return None
        return ServicePrincipal(_TOKEN, TenantPrincipal(user_id=user_id, tenant=scope))
