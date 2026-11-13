"""PostgreSQL-backed ``UserDirectory`` and ``MembershipDirectory`` (DS-1).

They implement the frozen Protocols in ``app.core.security.contracts`` unchanged and talk to the
three lookup functions in ``nexoro_auth`` as ``nexoro_app`` (``NOBYPASSRLS``, no table privileges).

Every call is ONE short transaction with the same three steps:

1. ``SELECT txid_current()``: the id the signed context is bound to;
2. ``SELECT set_config('app.ctx', <token>, true)``: the principal context for THIS user, signed
   with the backend's key, as a bound parameter and transaction-local (never logged, never reused);
3. ``SELECT ... FROM nexoro_auth.<function>(<user id>[, <tenant id>])``.

The user id signed in step 2 is the verified token subject (``authenticate`` passes exactly that),
so the database only ever answers for the user the backend has authenticated. Nothing is cached:
removal, suspension and deactivation apply on the next request.

Fail closed. No row means ``None`` (a 401 or a 404 above). A database that cannot be reached, a
refused context, a missing function or any other driver error is an
``InfrastructureUnavailableError`` (a generic 503): never an authorization decision, never a leak
of the driver's message. A row that contradicts the question (another user or tenant id) is also
refused, and a role the contract does not know is treated as "no membership".

The SQL is fully schema-qualified because ``nexoro_app`` has ``search_path = ''``.
"""

import logging
from collections.abc import Sequence
from typing import Any
from uuid import UUID

import psycopg
import sqlalchemy.exc
from sqlalchemy.engine import Connection, Engine

from app.core.security.contracts import TenantRole, TenantScope, UserRecord
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.db.principal_context import SETTING_NAME, PrincipalContextSigner

logger = logging.getLogger("nexoro.db")

_TXID = "SELECT pg_catalog.txid_current()"
_SET_CONTEXT = f"SELECT pg_catalog.set_config('{SETTING_NAME}', %s, true)"
_GET_USER = "SELECT user_id, is_active, is_platform_admin FROM nexoro_auth.get_active_user(%s)"
_RESOLVE = "SELECT tenant_id, role FROM nexoro_auth.resolve_membership(%s, %s)"
_LIST = "SELECT tenant_id, role FROM nexoro_auth.list_active_memberships(%s)"

_INSUFFICIENT_PRIVILEGE = "42501"

Row = Sequence[Any]


def _sqlstate(error: BaseException) -> str | None:
    original = getattr(error, "orig", error)
    state = getattr(original, "sqlstate", None)
    return state if isinstance(state, str) else None


def _unavailable(reason: InfrastructureReason) -> InfrastructureUnavailableError:
    return InfrastructureUnavailableError(reason)


def _lookup(
    engine: Engine,
    signer: PrincipalContextSigner,
    user_id: UUID,
    sql: str,
    params: tuple[object, ...],
) -> list[Row]:
    """Run one lookup as the principal ``user_id``. Raises only the 503 exception."""
    try:
        with engine.begin() as connection:
            rows = _run(connection, signer, user_id, sql, params)
    except InfrastructureUnavailableError:
        raise
    except (psycopg.Error, sqlalchemy.exc.SQLAlchemyError) as error:
        # The category only. The driver's text can hold host names, SQL or parameter values.
        reason = (
            InfrastructureReason.PRINCIPAL_REJECTED
            if _sqlstate(error) == _INSUFFICIENT_PRIVILEGE
            else InfrastructureReason.DIRECTORY
        )
        logger.warning("principal lookup failed (%s)", reason.value)
        raise _unavailable(reason) from None
    return rows


def _run(
    connection: Connection,
    signer: PrincipalContextSigner,
    user_id: UUID,
    sql: str,
    params: tuple[object, ...],
) -> list[Row]:
    txid = connection.exec_driver_sql(_TXID).scalar_one()
    token = signer.sign(user_id, int(txid))
    connection.exec_driver_sql(_SET_CONTEXT, (token,))
    return [tuple(row) for row in connection.exec_driver_sql(sql, params).all()]


def _as_uuid(value: object) -> UUID:
    return value if isinstance(value, UUID) else UUID(str(value))


class PostgresUserDirectory:
    """``UserDirectory`` over ``nexoro_auth.get_active_user``."""

    def __init__(self, engine: Engine, signer: PrincipalContextSigner) -> None:
        self._engine = engine
        self._signer = signer

    def get_active(self, user_id: UUID) -> UserRecord | None:
        rows = _lookup(self._engine, self._signer, user_id, _GET_USER, (user_id,))
        if not rows:
            return None
        if len(rows) != 1:
            raise _unavailable(InfrastructureReason.DIRECTORY)
        found, active, admin = rows[0]
        if (
            _as_uuid(found) != user_id
            or not isinstance(active, bool)
            or not isinstance(admin, bool)
        ):
            raise _unavailable(InfrastructureReason.DIRECTORY)
        if not active:  # the function never returns inactive users; refuse if it ever did
            return None
        return UserRecord(user_id=user_id, is_active=True, is_platform_admin=admin)


class PostgresMembershipDirectory:
    """``MembershipDirectory`` over ``nexoro_auth.resolve_membership`` and
    ``nexoro_auth.list_active_memberships``."""

    def __init__(self, engine: Engine, signer: PrincipalContextSigner) -> None:
        self._engine = engine
        self._signer = signer

    @staticmethod
    def _scope(row: Row) -> TenantScope | None:
        try:
            role = TenantRole(str(row[1]))
        except ValueError:
            return None  # an unknown role is "no membership", never a guess
        return TenantScope(tenant_id=_as_uuid(row[0]), role=role)

    def resolve(self, user_id: UUID, tenant_id: UUID) -> TenantScope | None:
        rows = _lookup(self._engine, self._signer, user_id, _RESOLVE, (user_id, tenant_id))
        if not rows:
            return None
        if len(rows) != 1 or _as_uuid(rows[0][0]) != tenant_id:
            raise _unavailable(InfrastructureReason.DIRECTORY)
        return self._scope(rows[0])

    def list_active(self, user_id: UUID) -> Sequence[TenantScope]:
        rows = _lookup(self._engine, self._signer, user_id, _LIST, (user_id,))
        scopes = [self._scope(row) for row in rows]
        return tuple(scope for scope in scopes if scope is not None)
