"""The names of the people in a workspace (``ac1_0001``). Each person writes only their own.
Text a person chose: for people to read, never logged and never part of a prompt."""

from typing import Annotated, Any, Protocol

from pydantic import Field
from sqlalchemy.engine import Engine

from app.core.security.contracts import PermissionDeniedError, TenantPrincipal
from app.db.tenant_context import TenantContextSigner
from app.db.tenant_tx import run_in_tenant_transaction
from app.skills.errors import InvalidReferenceError
from app.workspace_names import WorkspaceName

PersonName = Annotated[WorkspaceName, Field(max_length=60)]  # the same clean text, shorter


class People(Protocol):
    def names(self, principal: TenantPrincipal) -> dict[str, str]: ...

    def rename_me(self, principal: TenantPrincipal, name: str) -> None: ...


class PostgresPeople:
    def __init__(self, engine: Engine, signer: TenantContextSigner) -> None:
        self._engine, self._signer = engine, signer

    def _call(self, principal: TenantPrincipal, sql: str, *params: object) -> Any:
        return run_in_tenant_transaction(
            self._engine,
            self._signer,
            principal,
            lambda c: c.exec_driver_sql(sql, params).scalar_one(),
            known={
                "42501": PermissionDeniedError,
                "22023": InvalidReferenceError,
                "23514": InvalidReferenceError,
            },
        )

    def names(self, principal: TenantPrincipal) -> dict[str, str]:
        """By user id; a person without a name is left out."""
        return dict(self._call(principal, "SELECT nexoro_admin.people_names()"))

    def rename_me(self, principal: TenantPrincipal, name: str) -> None:
        self._call(principal, "SELECT nexoro_admin.set_my_name(%s)", name)
