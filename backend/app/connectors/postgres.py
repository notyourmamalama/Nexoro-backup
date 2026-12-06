# ruff: noqa: S608 - every interpolation is a module constant or a fixed fragment, never input
"""PostgreSQL connector repository as ``nexoro_app`` (DECISIONS S3b, migration ``cn1_0001``).

Each call is ONE transaction under the signed tenant context (``app.db.tenant_tx``). Row-level
security isolates the tenant and every statement also names ``tenant_id``. Only SEALED credentials
(``app.connectors.crypto``) reach SQL: this module never sees a token, and never selects the
credential table except in ``get_credential``, whose only caller opens it inside the executor.
Connection reads (``_CONNECTION``) have no credential column to select by construction.
"""

import json
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.engine import Connection as SqlConnection
from sqlalchemy.engine import Engine

from app.connectors.crypto import SealedSecret
from app.connectors.models import (
    Connection,
    ConnectionEvent,
    ConnectionEventType,
    ConnectionStatus,
    Execution,
    Grant,
)
from app.connectors.repository import NewConnection, NewExecution, NewOAuthState, OAuthState
from app.core.security.contracts import TenantNotFoundError, TenantPrincipal
from app.db.tenant_context import TenantContextSigner
from app.db.tenant_tx import run_in_tenant_transaction
from app.memory.postgres import Row, _build, _corrupt, _one, _rows
from app.skills.errors import ConflictError

_CONNECTION_COLUMNS = (
    "id, tenant_id, connector_id, label, auth_type, status, scopes, created_by, created_at, "
    "updated_at, revoked_at, credential_version, expires_at, metadata"
).split(", ")
_EXECUTION_COLUMNS = (
    "id, tenant_id, tool_id, tool_version, connection_id, agent_id, skill_id, skill_version, "
    "task_id, status, error_code, duration_ms, input_digest, output_bytes, created_by, created_at"
).split(", ")
_STATE_COLUMNS = (
    "state_hash, tenant_id, user_id, connector_id, scopes, label, key_id, nonce, ciphertext, "
    "expires_at"
)
CONNECTION, EXECUTION = ", ".join(_CONNECTION_COLUMNS), ", ".join(_EXECUTION_COLUMNS)

_INSERT_CONNECTION = (
    "INSERT INTO nexoro.connections (id, tenant_id, connector_id, label, auth_type, scopes, "
    "created_by, expires_at, metadata) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb) "
    f"RETURNING {CONNECTION}"
)
_INSERT_CREDENTIAL = (
    "INSERT INTO nexoro.connection_credentials (connection_id, tenant_id, key_id, nonce, "
    "ciphertext) VALUES (%s, %s, %s, %s, %s)"
)
_GET_CONNECTION = f"SELECT {CONNECTION} FROM nexoro.connections WHERE tenant_id = %s AND id = %s"
_GET_CREDENTIAL = (
    "SELECT c.key_id, c.nonce, c.ciphertext, n.credential_version "
    "FROM nexoro.connection_credentials AS c JOIN nexoro.connections AS n "
    "ON n.id = c.connection_id AND n.tenant_id = c.tenant_id "
    "WHERE c.tenant_id = %s AND c.connection_id = %s AND n.status = 'active' "
    "AND (n.expires_at IS NULL OR n.expires_at > pg_catalog.now())"
)
_BUMP_VERSION = (
    "UPDATE nexoro.connections SET credential_version = credential_version + 1, "
    "updated_at = pg_catalog.now() WHERE tenant_id = %s AND id = %s AND status = 'active' "
    f"AND credential_version = %s RETURNING {CONNECTION}"
)
_REPLACE_CREDENTIAL = (
    "UPDATE nexoro.connection_credentials SET key_id = %s, nonce = %s, ciphertext = %s, "
    "updated_at = pg_catalog.now() WHERE tenant_id = %s AND connection_id = %s"
)
_REVOKE = (
    "UPDATE nexoro.connections SET status = 'revoked', revoked_at = pg_catalog.now(), "
    "updated_at = pg_catalog.now() WHERE tenant_id = %s AND id = %s "
    f"AND status IN ('active', 'expired') RETURNING {CONNECTION}"
)
_EXPIRE = (
    "UPDATE nexoro.connections SET status = 'expired', updated_at = pg_catalog.now() "
    "WHERE tenant_id = %s AND id = %s AND status = 'active' "
    "AND (%s OR (expires_at IS NOT NULL AND expires_at <= pg_catalog.now())) "
    f"RETURNING {CONNECTION}"
)
_RECONNECT = (
    "UPDATE nexoro.connections SET status = 'active', expires_at = %s, "
    "credential_version = credential_version + 1, updated_at = pg_catalog.now() "
    f"WHERE tenant_id = %s AND id = %s AND status = 'expired' RETURNING {CONNECTION}"
)
_LOCK_CONNECTION = (
    f"SELECT {CONNECTION} FROM nexoro.connections WHERE tenant_id = %s AND id = %s "
    "AND status <> 'revoked' FOR UPDATE"
)
_EVENT_COLUMNS = "id, tenant_id, connection_id, event_type, actor_id, agent_id, detail, created_at"
_INSERT_EVENT = (
    "INSERT INTO nexoro.connection_events (id, tenant_id, connection_id, event_type, actor_id, "
    "agent_id, detail) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)"
)
_LIST_EVENTS = (
    f"SELECT {_EVENT_COLUMNS} FROM nexoro.connection_events WHERE tenant_id = %s "
    "AND connection_id = %s ORDER BY created_at DESC, id DESC LIMIT %s"
)
_CONNECTED_ACCOUNT = (
    "SELECT detail->>'account' FROM nexoro.connection_events WHERE tenant_id = %s "
    "AND connection_id = %s AND event_type = 'created' LIMIT 1"
)
_NOTE_REFUSAL = (
    "INSERT INTO nexoro.connection_refresh_refusals (tenant_id, connection_id, credential_version) "
    "VALUES (%s, %s, %s) ON CONFLICT (tenant_id, connection_id) DO UPDATE "
    "SET credential_version = EXCLUDED.credential_version, refused_at = pg_catalog.now() "
    "WHERE connection_refresh_refusals.credential_version <= EXCLUDED.credential_version"
)
_REFUSED = (
    "SELECT r.connection_id FROM nexoro.connection_refresh_refusals AS r "
    "JOIN nexoro.connections AS c ON c.id = r.connection_id AND c.tenant_id = r.tenant_id "
    "WHERE r.tenant_id = %s AND c.status = 'active' AND c.credential_version = r.credential_version"
)
_WIPE_CREDENTIAL = (
    "DELETE FROM nexoro.connection_credentials WHERE tenant_id = %s AND connection_id = %s"
)
_INSERT_STATE = (
    "INSERT INTO nexoro.oauth_states (state_hash, tenant_id, user_id, connector_id, scopes, label, "
    "key_id, nonce, ciphertext, expires_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, "
    "pg_catalog.now() + pg_catalog.make_interval(secs => %s)) RETURNING expires_at"
)
_CONSUME_STATE = (
    "UPDATE nexoro.oauth_states SET consumed_at = pg_catalog.now() WHERE tenant_id = %s "
    "AND state_hash = %s AND user_id = %s AND consumed_at IS NULL "
    f"AND expires_at > pg_catalog.now() RETURNING {_STATE_COLUMNS}"
)
_INSERT_EXECUTION = (
    "INSERT INTO nexoro.tool_executions (id, tenant_id, tool_id, tool_version, connection_id, "
    "agent_id, skill_id, skill_version, task_id, status, error_code, duration_ms, input_digest, "
    f"output_bytes, created_by) VALUES ({', '.join(['%s'] * 15)}) RETURNING {EXECUTION}"
)

_GRANT_COLUMNS = "connection_id, agent_id, tenant_id, granted_by, created_at".split(", ")
GRANT = ", ".join(_GRANT_COLUMNS)
_INSERT_GRANT = (
    "INSERT INTO nexoro.connection_agent_grants (connection_id, agent_id, tenant_id, granted_by) "
    f"VALUES (%s, %s, %s, %s) RETURNING {GRANT}"
)
_DELETE_GRANT = (
    "DELETE FROM nexoro.connection_agent_grants WHERE tenant_id = %s AND connection_id = %s "
    "AND agent_id = %s RETURNING agent_id"
)

_KNOWN = {
    "23505": ConflictError,  # a state hash or connection id already exists
    "23503": TenantNotFoundError,  # no such agent, connection, skill version or task in this tenant
}


def _connection(row: Row, tenant: UUID) -> Connection:
    return _build(Connection, _CONNECTION_COLUMNS, row, tenant)


def _event(
    c: SqlConnection,
    principal: TenantPrincipal,
    connection_id: UUID,
    kind: ConnectionEventType,
    agent_id: UUID | None = None,
    **detail: Any,
) -> None:
    """One lifecycle fact, written in the SAME transaction as the change it describes. The detail is
    built by the callers from ids, scope names and field names only."""
    c.exec_driver_sql(
        _INSERT_EVENT,
        (
            uuid4(),
            principal.tenant.tenant_id,
            connection_id,
            kind.value,
            principal.user_id,
            agent_id,
            json.dumps(detail, default=str),
        ),
    )


def _sealed(key_id: str, nonce: Any, ciphertext: Any) -> SealedSecret:
    return SealedSecret(key_id, bytes(nonce), bytes(ciphertext))


class PostgresConnectorRepository:
    def __init__(self, engine: Engine, signer: TenantContextSigner) -> None:
        self._engine = engine
        self._signer = signer

    def _run(self, principal: TenantPrincipal, work: Any) -> Any:
        return run_in_tenant_transaction(self._engine, self._signer, principal, work, _KNOWN)

    def insert_connection(
        self, principal: TenantPrincipal, new: NewConnection, sealed: SealedSecret
    ) -> Connection:
        tenant = principal.tenant.tenant_id
        params = (
            new.id,
            tenant,
            new.connector_id,
            new.label,
            new.auth_type.value,
            new.scopes,
            principal.user_id,
            new.expires_at,
            json.dumps(new.metadata),
        )

        def work(c: SqlConnection) -> Connection:
            stored = _one(_rows(c, _INSERT_CONNECTION, params))
            if stored is None:
                raise _corrupt()
            c.exec_driver_sql(
                _INSERT_CREDENTIAL, (new.id, tenant, sealed.key_id, sealed.nonce, sealed.ciphertext)
            )
            _event(
                c,
                principal,
                new.id,
                ConnectionEventType.CREATED,
                connector=new.connector_id,
                scopes=list(new.scopes),
                expires_at=new.expires_at.isoformat() if new.expires_at else None,
                account=new.account,
            )
            return _connection(stored, tenant)

        result: Connection = self._run(principal, work)
        return result

    def get_connection(self, principal: TenantPrincipal, connection_id: UUID) -> Connection | None:
        tenant = principal.tenant.tenant_id
        rows: list[Row] = self._run(
            principal, lambda c: _rows(c, _GET_CONNECTION, (tenant, connection_id))
        )
        found = _one(rows)
        return _connection(found, tenant) if found else None

    def list_connections(
        self,
        principal: TenantPrincipal,
        *,
        status: ConnectionStatus | None,
        connector_id: str | None,
        limit: int,
    ) -> list[Connection]:
        tenant = principal.tenant.tenant_id
        where: list[str] = ["tenant_id = %s"]
        params: list[Any] = [tenant]
        for column, value in (
            ("status", status.value if status else None),
            ("connector_id", connector_id),
        ):
            if value is not None:
                where.append(f"{column} = %s")
                params.append(value)
        sql = (
            f"SELECT {CONNECTION} FROM nexoro.connections WHERE {' AND '.join(where)} "
            "ORDER BY created_at DESC, id DESC LIMIT %s"
        )
        args = (*params, limit)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, args))
        return [_connection(r, tenant) for r in rows]

    def get_credential(
        self, principal: TenantPrincipal, connection_id: UUID
    ) -> tuple[SealedSecret, int] | None:
        tenant = principal.tenant.tenant_id
        rows: list[Row] = self._run(
            principal, lambda c: _rows(c, _GET_CREDENTIAL, (tenant, connection_id))
        )
        found = _one(rows)
        return (_sealed(found[0], found[1], found[2]), int(found[3])) if found else None

    def replace_credential(
        self,
        principal: TenantPrincipal,
        connection_id: UUID,
        sealed: SealedSecret,
        expected_version: int,
    ) -> Connection | None:
        tenant = principal.tenant.tenant_id

        def work(c: SqlConnection) -> Connection | None:
            row = _one(_rows(c, _BUMP_VERSION, (tenant, connection_id, expected_version)))
            if row is None:
                return None  # another refresh won, or the connection was revoked
            c.exec_driver_sql(
                _REPLACE_CREDENTIAL,
                (sealed.key_id, sealed.nonce, sealed.ciphertext, tenant, connection_id),
            )
            _event(
                c,
                principal,
                connection_id,
                ConnectionEventType.ROTATED,
                version=expected_version + 1,
            )
            return _connection(row, tenant)

        result: Connection | None = self._run(principal, work)
        return result

    def revoke_connection(
        self, principal: TenantPrincipal, connection_id: UUID, provider_revocation: str
    ) -> Connection | None:
        tenant = principal.tenant.tenant_id

        def work(c: SqlConnection) -> Connection | None:
            row = _one(_rows(c, _REVOKE, (tenant, connection_id)))
            if row is None:
                return None
            c.exec_driver_sql(_WIPE_CREDENTIAL, (tenant, connection_id))
            _event(
                c,
                principal,
                connection_id,
                ConnectionEventType.REVOKED,
                provider_revocation=provider_revocation,
            )
            return _connection(row, tenant)

        result: Connection | None = self._run(principal, work)
        return result

    def update_connection(
        self, principal: TenantPrincipal, connection_id: UUID, changes: dict[str, Any]
    ) -> Connection | None:
        tenant = principal.tenant.tenant_id
        fields = [k for k in ("label", "scopes", "expires_at", "metadata") if k in changes]

        def work(c: SqlConnection) -> Connection | None:
            before = _one(_rows(c, _LOCK_CONNECTION, (tenant, connection_id)))
            if before is None:
                return None
            if not fields:
                return _connection(before, tenant)
            sets = ", ".join(f"{k} = %s" + ("::jsonb" if k == "metadata" else "") for k in fields)
            values = [json.dumps(changes[k]) if k == "metadata" else changes[k] for k in fields]
            sql = (
                f"UPDATE nexoro.connections SET {sets}, updated_at = pg_catalog.now() "
                f"WHERE tenant_id = %s AND id = %s RETURNING {CONNECTION}"
            )
            row = _one(_rows(c, sql, (*values, tenant, connection_id)))
            if row is None:
                return None
            _event(c, principal, connection_id, ConnectionEventType.UPDATED, fields=sorted(fields))
            if "scopes" in changes:
                _event(
                    c,
                    principal,
                    connection_id,
                    ConnectionEventType.SCOPES_CHANGED,
                    before=list(_connection(before, tenant).scopes),
                    after=list(changes["scopes"]),
                )
            return _connection(row, tenant)

        result: Connection | None = self._run(principal, work)
        return result

    def expire_connection(
        self, principal: TenantPrincipal, connection_id: UUID, *, force: bool
    ) -> Connection | None:
        tenant = principal.tenant.tenant_id

        def work(c: SqlConnection) -> Connection | None:
            row = _one(_rows(c, _EXPIRE, (tenant, connection_id, force)))
            if row is None:
                return None
            c.exec_driver_sql(_WIPE_CREDENTIAL, (tenant, connection_id))
            _event(c, principal, connection_id, ConnectionEventType.EXPIRED, forced=force)
            return _connection(row, tenant)

        result: Connection | None = self._run(principal, work)
        return result

    def reconnect_connection(
        self,
        principal: TenantPrincipal,
        connection_id: UUID,
        sealed: SealedSecret,
        expires_at: datetime | None,
    ) -> Connection | None:
        tenant = principal.tenant.tenant_id

        def work(c: SqlConnection) -> Connection | None:
            row = _one(_rows(c, _RECONNECT, (expires_at, tenant, connection_id)))
            if row is None:
                return None
            c.exec_driver_sql(
                _INSERT_CREDENTIAL,
                (connection_id, tenant, sealed.key_id, sealed.nonce, sealed.ciphertext),
            )
            connection = _connection(row, tenant)
            _event(
                c,
                principal,
                connection_id,
                ConnectionEventType.RECONNECTED,
                version=connection.credential_version,
                expires_at=expires_at.isoformat() if expires_at else None,
            )
            return connection

        result: Connection | None = self._run(principal, work)
        return result

    def log_event(
        self,
        principal: TenantPrincipal,
        connection_id: UUID,
        kind: ConnectionEventType,
        agent_id: UUID | None = None,
        **detail: Any,
    ) -> None:
        self._run(
            principal, lambda c: _event(c, principal, connection_id, kind, agent_id, **detail)
        )

    def list_events(
        self, principal: TenantPrincipal, connection_id: UUID, limit: int
    ) -> list[ConnectionEvent]:
        tenant = principal.tenant.tenant_id
        rows: list[Row] = self._run(
            principal, lambda c: _rows(c, _LIST_EVENTS, (tenant, connection_id, limit))
        )
        return [_build(ConnectionEvent, _EVENT_COLUMNS.split(", "), r, tenant) for r in rows]

    def record_refresh_refusal(
        self, principal: TenantPrincipal, connection_id: UUID, credential_version: int
    ) -> None:
        params = (principal.tenant.tenant_id, connection_id, credential_version)
        self._run(principal, lambda c: c.exec_driver_sql(_NOTE_REFUSAL, params) and None)

    def refused_connections(self, principal: TenantPrincipal) -> set[UUID]:
        tenant = principal.tenant.tenant_id
        rows: list[Row] = self._run(principal, lambda c: _rows(c, _REFUSED, (tenant,)))
        return {UUID(str(r[0])) for r in rows}

    def connected_account(self, principal: TenantPrincipal, connection_id: UUID) -> str | None:
        tenant = principal.tenant.tenant_id
        rows: list[Row] = self._run(
            principal, lambda c: _rows(c, _CONNECTED_ACCOUNT, (tenant, connection_id))
        )
        return str(rows[0][0]) if rows and rows[0][0] is not None else None

    def insert_oauth_state(self, principal: TenantPrincipal, new: NewOAuthState) -> datetime:
        params = (
            new.state_hash,
            principal.tenant.tenant_id,
            principal.user_id,
            new.connector_id,
            new.scopes,
            new.label,
            new.verifier.key_id,
            new.verifier.nonce,
            new.verifier.ciphertext,
            float(new.ttl_seconds),
        )
        rows: list[Row] = self._run(principal, lambda c: _rows(c, _INSERT_STATE, params))
        row = _one(rows)
        if row is None:
            raise _corrupt()
        expires: datetime = row[0]
        return expires

    def consume_oauth_state(self, principal: TenantPrincipal, state_hash: str) -> OAuthState | None:
        tenant = principal.tenant.tenant_id
        args = (tenant, state_hash, principal.user_id)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, _CONSUME_STATE, args))
        row = _one(rows)
        if row is None:
            return None
        if row[1] != tenant:
            raise _corrupt()
        return OAuthState(
            state_hash=row[0],
            tenant_id=row[1],
            user_id=row[2],
            connector_id=row[3],
            scopes=list(row[4]),
            label=row[5],
            verifier=_sealed(row[6], row[7], row[8]),
            expires_at=row[9],
        )

    def add_grant(self, principal: TenantPrincipal, connection_id: UUID, agent_id: UUID) -> Grant:
        tenant = principal.tenant.tenant_id
        params = (connection_id, agent_id, tenant, principal.user_id)

        def work(c: SqlConnection) -> Grant:
            row = _one(_rows(c, _INSERT_GRANT, params))
            if row is None:
                raise _corrupt()
            _event(c, principal, connection_id, ConnectionEventType.GRANTED, agent_id)
            return _build(Grant, _GRANT_COLUMNS, row, tenant)

        granted: Grant = self._run(principal, work)
        return granted

    def remove_grant(self, principal: TenantPrincipal, connection_id: UUID, agent_id: UUID) -> bool:
        args = (principal.tenant.tenant_id, connection_id, agent_id)

        def work(c: SqlConnection) -> bool:
            if _one(_rows(c, _DELETE_GRANT, args)) is None:
                return False
            _event(c, principal, connection_id, ConnectionEventType.UNGRANTED, agent_id)
            return True

        removed: bool = self._run(principal, work)
        return removed

    def list_grants(
        self,
        principal: TenantPrincipal,
        *,
        connection_id: UUID | None,
        agent_id: UUID | None,
    ) -> list[Grant]:
        tenant = principal.tenant.tenant_id
        where: list[str] = ["tenant_id = %s"]
        params: list[Any] = [tenant]
        for column, value in (("connection_id", connection_id), ("agent_id", agent_id)):
            if value is not None:
                where.append(f"{column} = %s")
                params.append(value)
        sql = (
            f"SELECT {GRANT} FROM nexoro.connection_agent_grants WHERE {' AND '.join(where)} "
            "ORDER BY created_at, agent_id"
        )
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, tuple(params)))
        return [_build(Grant, _GRANT_COLUMNS, r, tenant) for r in rows]

    def insert_execution(self, principal: TenantPrincipal, new: NewExecution) -> Execution:
        tenant = principal.tenant.tenant_id
        params = (
            new.id,
            tenant,
            new.tool_id,
            new.tool_version,
            new.connection_id,
            new.agent_id,
            new.skill_id,
            new.skill_version,
            new.task_id,
            new.status.value,
            new.error_code,
            new.duration_ms,
            new.input_digest,
            new.output_bytes,
            principal.user_id,
        )
        rows: list[Row] = self._run(principal, lambda c: _rows(c, _INSERT_EXECUTION, params))
        row = _one(rows)
        if row is None:
            raise _corrupt()
        return _build(Execution, _EXECUTION_COLUMNS, row, tenant)

    def list_executions(
        self,
        principal: TenantPrincipal,
        *,
        tool_id: str | None,
        agent_id: UUID | None,
        task_id: UUID | None,
        connection_id: UUID | None,
        limit: int,
    ) -> list[Execution]:
        tenant = principal.tenant.tenant_id
        where: list[str] = ["tenant_id = %s"]
        params: list[Any] = [tenant]
        for column, value in (
            ("tool_id", tool_id),
            ("agent_id", agent_id),
            ("task_id", task_id),
            ("connection_id", connection_id),
        ):
            if value is not None:
                where.append(f"{column} = %s")
                params.append(value)
        sql = (
            f"SELECT {EXECUTION} FROM nexoro.tool_executions WHERE {' AND '.join(where)} "
            "ORDER BY created_at DESC, id DESC LIMIT %s"
        )
        args = (*params, limit)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, args))
        return [_build(Execution, _EXECUTION_COLUMNS, r, tenant) for r in rows]
