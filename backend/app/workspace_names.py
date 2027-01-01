"""A workspace's name (``wn1_0001``): every member reads it, its owner changes it, staff through
``app.admin.postgres``. Plain text for people: never logged and never part of a prompt."""

from typing import Annotated, Protocol

from pydantic import AfterValidator
from sqlalchemy.engine import Connection, Engine

from app.core.security.contracts import PermissionDeniedError, TenantPrincipal, TenantRole
from app.db.tenant_context import TenantContextSigner
from app.db.tenant_tx import run_in_tenant_transaction
from app.skills.errors import InvalidReferenceError

MAX_LENGTH = 80
# code points the database refuses too (``app.admin.name_sql.UNCLEAN``)
UNCLEAN = (
    (1, 31), (127, 159), (173, 173), (1564, 1564), (8203, 8203), (8206, 8207),
    (8232, 8238), (8288, 8303), (65279, 65279), (917504, 917631),
)  # fmt: skip


def clean(text: str) -> str:
    name = text.strip()
    if not 1 <= len(name) <= MAX_LENGTH:
        raise ValueError(f"a name has 1 to {MAX_LENGTH} characters")
    if not any(ch.isalnum() for ch in name):
        raise ValueError("a name needs a letter or a digit")
    if any(ch == "\x00" or any(a <= ord(ch) <= b for a, b in UNCLEAN) for ch in name):
        raise ValueError("a name cannot hold line breaks or hidden characters")
    return name


WorkspaceName = Annotated[str, AfterValidator(clean)]

_NEWEST = (
    "SELECT name FROM nexoro.workspace_names WHERE tenant_id = %s ORDER BY number DESC LIMIT 1"
)
_ADD = "INSERT INTO nexoro.workspace_names (tenant_id, name, set_by) VALUES (%s, %s, %s)"


class WorkspaceNames(Protocol):
    def read(self, principal: TenantPrincipal) -> str | None: ...

    def rename(self, principal: TenantPrincipal, name: str) -> None: ...


class PostgresWorkspaceNames:
    def __init__(self, engine: Engine, signer: TenantContextSigner) -> None:
        self._engine, self._signer = engine, signer

    def read(self, principal: TenantPrincipal) -> str | None:
        return run_in_tenant_transaction(
            self._engine, self._signer, principal, lambda c: self._newest(c, principal)
        )

    def _newest(self, c: Connection, principal: TenantPrincipal) -> str | None:
        return c.exec_driver_sql(_NEWEST, (principal.tenant.tenant_id,)).scalar()

    def rename(self, principal: TenantPrincipal, name: str) -> None:
        """Only an owner; the database asks for the role again."""
        if principal.tenant.role is not TenantRole.OWNER:
            raise PermissionDeniedError

        def work(c: Connection) -> None:
            if self._newest(c, principal) != name:
                c.exec_driver_sql(_ADD, (principal.tenant.tenant_id, name, principal.user_id))

        run_in_tenant_transaction(
            self._engine, self._signer, principal, work, known={"23514": InvalidReferenceError}
        )
