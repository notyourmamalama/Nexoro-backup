"""What each person has seen of a workspace's notifications and switched off (``nt1_0001``).
They are worked out from tasks and approvals. Each person reaches only their own marks."""

from collections.abc import Sequence
from datetime import datetime
from typing import Any, Literal, Protocol
from uuid import UUID

from pydantic import AwareDatetime, BaseModel
from sqlalchemy.engine import Engine

from app.core.security.contracts import PermissionDeniedError, TenantPrincipal
from app.db.tenant_context import TenantContextSigner
from app.db.tenant_tx import run_in_tenant_transaction
from app.skills.errors import InvalidReferenceError

Kind = Literal["ready", "failed"]  # a waiting approval cannot be switched off


class NoticeState(BaseModel):
    read_until: AwareDatetime  # finished requests up to here count as read
    read: list[UUID]  # read one by one: approvals, and requests that finished later
    off: list[Kind]


class Notices(Protocol):
    def state(self, principal: TenantPrincipal) -> NoticeState: ...

    def read(
        self, principal: TenantPrincipal, until: datetime | None, ids: Sequence[UUID]
    ) -> NoticeState: ...

    def choose(self, principal: TenantPrincipal, off: Sequence[Kind]) -> NoticeState: ...


class PostgresNotices:
    def __init__(self, engine: Engine, signer: TenantContextSigner) -> None:
        self._engine, self._signer = engine, signer

    def _call(self, principal: TenantPrincipal, sql: str, *params: Any) -> NoticeState:
        found = run_in_tenant_transaction(
            self._engine,
            self._signer,
            principal,
            lambda c: c.exec_driver_sql(sql, params).scalar_one(),
            known={"42501": PermissionDeniedError, "23514": InvalidReferenceError},
        )
        return NoticeState.model_validate(found)

    def state(self, principal: TenantPrincipal) -> NoticeState:
        return self._call(principal, "SELECT nexoro_admin.notice_state()")

    def read(
        self, principal: TenantPrincipal, until: datetime | None, ids: Sequence[UUID]
    ) -> NoticeState:
        sql = "SELECT nexoro_admin.read_notices(%s::timestamptz, %s::uuid[])"
        return self._call(principal, sql, until, list(ids))

    def choose(self, principal: TenantPrincipal, off: Sequence[Kind]) -> NoticeState:
        return self._call(principal, "SELECT nexoro_admin.choose_notices(%s::text[])", list(off))
