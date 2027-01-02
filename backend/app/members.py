"""The people of a workspace, managed by its owners (``tm1_0001``). Database only: email addresses
and invitations belong to the sign-in service (``app.admin.invites``)."""

from typing import Any, Literal, Protocol, cast
from uuid import UUID

from sqlalchemy.engine import Engine

from app.core.security.contracts import PermissionDeniedError, TenantPrincipal, TenantRole
from app.db.tenant_context import TenantContextSigner
from app.db.tenant_tx import run_in_tenant_transaction
from app.skills.errors import InvalidReferenceError

Outcome = Literal["ok", "unknown", "exists", "refused", "full", "limit", "last_owner"]


class Members(Protocol):
    def read(self, principal: TenantPrincipal) -> dict[str, Any]: ...

    def record_invite(self, principal: TenantPrincipal, user: UUID | None) -> Outcome: ...

    def add(self, principal: TenantPrincipal, user: UUID, role: str) -> Outcome: ...

    def change(self, principal: TenantPrincipal, user: UUID, role: str | None) -> Outcome: ...


class PostgresMembers:
    def __init__(self, engine: Engine, signer: TenantContextSigner) -> None:
        self._engine, self._signer = engine, signer

    def _call(self, principal: TenantPrincipal, sql: str, *params: object) -> Any:
        """Only an owner; the database asks for the role again."""
        if principal.tenant.role is not TenantRole.OWNER:
            raise PermissionDeniedError
        return run_in_tenant_transaction(
            self._engine,
            self._signer,
            principal,
            lambda c: c.exec_driver_sql(sql, params).scalar_one(),
            known={"42501": PermissionDeniedError, "22023": InvalidReferenceError},
        )

    def read(self, principal: TenantPrincipal) -> dict[str, Any]:
        found = self._call(principal, "SELECT nexoro_admin.list_members()")
        return cast(dict[str, Any], found)

    def record_invite(self, principal: TenantPrincipal, user: UUID | None) -> Outcome:
        """Count one invitation, before any email is sent."""
        done = self._call(principal, "SELECT nexoro_admin.record_invite(%s)", user)
        return cast(Outcome, done)

    def add(self, principal: TenantPrincipal, user: UUID, role: str) -> Outcome:
        done = self._call(principal, "SELECT nexoro_admin.add_member(%s, %s)", user, role)
        return cast(Outcome, done)

    def change(self, principal: TenantPrincipal, user: UUID, role: str | None) -> Outcome:
        """A new role, or None to remove the person."""
        done = self._call(principal, "SELECT nexoro_admin.change_member(%s, %s)", user, role)
        return cast(Outcome, done)
