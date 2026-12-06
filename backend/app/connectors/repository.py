"""Tenant-scoped connection, OAuth-state and execution storage. Every method takes the verified
``TenantPrincipal`` and can only see that tenant's rows. Sealed credentials are the only secret
that crosses this interface, already encrypted (``app.connectors.crypto``); there is no method
that returns or accepts a plaintext one, and no method reads across tenants.

``InMemoryRepository`` is for tests; ``app.connectors.postgres`` is the real one (``cn1_0001``).
The store is the clock (``now()`` in PostgreSQL), so durations are passed, not timestamps.
"""

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from uuid import UUID, uuid4

from app.connectors.crypto import SealedSecret
from app.connectors.models import (
    AuthType,
    Connection,
    ConnectionEvent,
    ConnectionEventType,
    ConnectionStatus,
    Execution,
    ExecutionStatus,
    Grant,
)
from app.core.security.contracts import TenantPrincipal
from app.skills.errors import ConflictError


@dataclass(frozen=True)
class NewConnection:
    id: UUID
    connector_id: str
    label: str
    auth_type: AuthType
    scopes: list[str]
    expires_at: datetime | None = None
    metadata: dict[str, str] = field(default_factory=dict)
    account: str | None = None  # fingerprint of the provider account, kept in the ``created`` event


@dataclass(frozen=True)
class NewOAuthState:
    state_hash: str  # sha256 hex of the state: the state itself is never stored
    connector_id: str
    scopes: list[str]
    label: str
    verifier: SealedSecret  # the PKCE verifier, sealed
    ttl_seconds: int


@dataclass(frozen=True)
class OAuthState:
    state_hash: str
    tenant_id: UUID
    user_id: UUID
    connector_id: str
    scopes: list[str]
    label: str
    verifier: SealedSecret
    expires_at: datetime


@dataclass(frozen=True)
class NewExecution:
    id: UUID
    tool_id: str
    tool_version: int
    connection_id: UUID
    agent_id: UUID
    skill_id: UUID | None
    skill_version: int | None
    task_id: UUID | None
    status: ExecutionStatus
    error_code: str | None
    duration_ms: int
    input_digest: str
    output_bytes: int | None


class ConnectorRepository(Protocol):
    def log_event(
        self,
        principal: TenantPrincipal,
        connection_id: UUID,
        kind: ConnectionEventType,
        agent_id: UUID | None = None,
        **detail: Any,
    ) -> None:
        """Add one fact to a connection's append-only audit trail: ids and fixed words only."""
        ...

    def insert_connection(
        self, principal: TenantPrincipal, new: NewConnection, sealed: SealedSecret
    ) -> Connection:
        """The connection and its credential, atomically."""
        ...

    def get_connection(
        self, principal: TenantPrincipal, connection_id: UUID
    ) -> Connection | None: ...

    def list_connections(
        self,
        principal: TenantPrincipal,
        *,
        status: ConnectionStatus | None,
        connector_id: str | None,
        limit: int,
    ) -> list[Connection]: ...

    def get_credential(
        self, principal: TenantPrincipal, connection_id: UUID
    ) -> tuple[SealedSecret, int] | None:
        """The sealed credential and its version, of an ACTIVE connection only."""
        ...

    def replace_credential(
        self,
        principal: TenantPrincipal,
        connection_id: UUID,
        sealed: SealedSecret,
        expected_version: int,
    ) -> Connection | None:
        """Compare-and-set on the version: None when another refresh won or it was revoked."""
        ...

    def revoke_connection(
        self, principal: TenantPrincipal, connection_id: UUID, provider_revocation: str
    ) -> Connection | None:
        """active -> revoked and the credential deleted, atomically; None if not active. The
        ``revoked`` event records ``provider_revocation`` (``confirmed`` or ``unconfirmed``)."""
        ...

    def update_connection(
        self, principal: TenantPrincipal, connection_id: UUID, changes: dict[str, Any]
    ) -> Connection | None:
        """Apply ``label`` / ``scopes`` / ``expires_at`` / ``metadata`` to a connection that is not
        revoked. None if missing or revoked. Records ``updated`` (and ``scopes_changed``)."""
        ...

    def expire_connection(
        self, principal: TenantPrincipal, connection_id: UUID, *, force: bool
    ) -> Connection | None:
        """active -> expired and the credential wiped, atomically, when its time has come (or
        ``force``). None if not active, or not yet due. Records ``expired``."""
        ...

    def reconnect_connection(
        self,
        principal: TenantPrincipal,
        connection_id: UUID,
        sealed: SealedSecret,
        expires_at: datetime | None,
    ) -> Connection | None:
        """expired -> active with NEW sealed credentials; None if not expired. Records
        ``reconnected``."""
        ...

    def list_events(
        self, principal: TenantPrincipal, connection_id: UUID, limit: int
    ) -> list[ConnectionEvent]: ...

    def record_refresh_refusal(
        self, principal: TenantPrincipal, connection_id: UUID, credential_version: int
    ) -> None:
        """The provider refused to refresh THIS credential version. Idempotent; an older version
        never replaces a newer one. Nothing else about the connection changes."""
        ...

    def refused_connections(self, principal: TenantPrincipal) -> set[UUID]:
        """Active connections whose CURRENT credential version was refused a refresh."""
        ...

    def connected_account(self, principal: TenantPrincipal, connection_id: UUID) -> str | None:
        """The account fingerprint recorded when it was first connected, if any. The trail is
        append-only, so nobody can rewrite it, and it outlives the credential."""
        ...

    def insert_oauth_state(self, principal: TenantPrincipal, new: NewOAuthState) -> datetime: ...

    def consume_oauth_state(self, principal: TenantPrincipal, state_hash: str) -> OAuthState | None:
        """Single use: returns the state once, only to the user and tenant that started it, only
        before it expires. Everything else (replay, forgery, another tenant) is None."""
        ...

    def add_grant(self, principal: TenantPrincipal, connection_id: UUID, agent_id: UUID) -> Grant:
        """ConflictError if it already exists; the agent and connection must be this tenant's."""
        ...

    def remove_grant(
        self, principal: TenantPrincipal, connection_id: UUID, agent_id: UUID
    ) -> bool: ...

    def list_grants(
        self,
        principal: TenantPrincipal,
        *,
        connection_id: UUID | None,
        agent_id: UUID | None,
    ) -> list[Grant]: ...

    def insert_execution(self, principal: TenantPrincipal, new: NewExecution) -> Execution: ...

    def list_executions(
        self,
        principal: TenantPrincipal,
        *,
        tool_id: str | None,
        agent_id: UUID | None,
        task_id: UUID | None,
        connection_id: UUID | None,
        limit: int,
    ) -> list[Execution]: ...


class InMemoryRepository:
    def __init__(self, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._connections: dict[tuple[UUID, UUID], Connection] = {}
        self._credentials: dict[tuple[UUID, UUID], SealedSecret] = {}
        self._refusals: dict[tuple[UUID, UUID], int] = {}  # refused credential version
        self._states: dict[tuple[UUID, str], tuple[OAuthState, bool]] = {}
        self._executions: list[Execution] = []
        self._grants: dict[tuple[UUID, UUID, UUID], Grant] = {}  # (tenant, connection, agent)
        self._events: list[ConnectionEvent] = []

    def _log(
        self,
        principal: TenantPrincipal,
        connection_id: UUID,
        kind: ConnectionEventType,
        agent_id: UUID | None = None,
        **detail: Any,
    ) -> None:
        self.log_event(principal, connection_id, kind, agent_id, **detail)

    def log_event(
        self,
        principal: TenantPrincipal,
        connection_id: UUID,
        kind: ConnectionEventType,
        agent_id: UUID | None = None,
        **detail: Any,
    ) -> None:
        self._events.append(
            ConnectionEvent(
                id=uuid4(),
                tenant_id=principal.tenant.tenant_id,
                connection_id=connection_id,
                event_type=kind,
                actor_id=principal.user_id,
                agent_id=agent_id,
                detail=detail,
                created_at=self._clock(),
            )
        )

    def insert_connection(
        self, principal: TenantPrincipal, new: NewConnection, sealed: SealedSecret
    ) -> Connection:
        tenant, now = principal.tenant.tenant_id, self._clock()
        with self._lock:
            connection = Connection(
                id=new.id,
                tenant_id=tenant,
                connector_id=new.connector_id,
                label=new.label,
                auth_type=new.auth_type,
                status=ConnectionStatus.ACTIVE,
                scopes=list(new.scopes),
                created_by=principal.user_id,
                created_at=now,
                updated_at=now,
                revoked_at=None,
                credential_version=1,
                expires_at=new.expires_at,
                metadata=dict(new.metadata),
            )
            if (tenant, new.id) in self._connections:
                raise ConflictError
            self._connections[(tenant, new.id)] = connection
            self._credentials[(tenant, new.id)] = sealed
            self._log(
                principal,
                new.id,
                ConnectionEventType.CREATED,
                connector=new.connector_id,
                scopes=list(new.scopes),
                expires_at=new.expires_at.isoformat() if new.expires_at else None,
                account=new.account,
            )
            return connection

    def get_connection(self, principal: TenantPrincipal, connection_id: UUID) -> Connection | None:
        return self._connections.get((principal.tenant.tenant_id, connection_id))

    def list_connections(
        self,
        principal: TenantPrincipal,
        *,
        status: ConnectionStatus | None,
        connector_id: str | None,
        limit: int,
    ) -> list[Connection]:
        tenant = principal.tenant.tenant_id
        rows = [
            c
            for c in self._connections.values()
            if c.tenant_id == tenant
            and (status is None or c.status is status)
            and (connector_id is None or c.connector_id == connector_id)
        ]
        rows.sort(key=lambda c: (c.created_at, str(c.id)), reverse=True)
        return rows[:limit]

    def get_credential(
        self, principal: TenantPrincipal, connection_id: UUID
    ) -> tuple[SealedSecret, int] | None:
        key = (principal.tenant.tenant_id, connection_id)
        connection, sealed = self._connections.get(key), self._credentials.get(key)
        if connection is None or sealed is None or connection.status is not ConnectionStatus.ACTIVE:
            return None
        if connection.expires_at is not None and connection.expires_at <= self._clock():
            return None  # past its time: no credential is handed out, whatever the stored status
        return sealed, connection.credential_version

    def replace_credential(
        self,
        principal: TenantPrincipal,
        connection_id: UUID,
        sealed: SealedSecret,
        expected_version: int,
    ) -> Connection | None:
        key = (principal.tenant.tenant_id, connection_id)
        with self._lock:
            connection = self._connections.get(key)
            if (
                connection is None
                or connection.status is not ConnectionStatus.ACTIVE
                or connection.credential_version != expected_version
            ):
                return None
            changed = connection.model_copy(
                update={"credential_version": expected_version + 1, "updated_at": self._clock()}
            )
            self._connections[key] = changed
            self._credentials[key] = sealed
            self._log(
                principal, connection_id, ConnectionEventType.ROTATED, version=expected_version + 1
            )
            return changed

    def revoke_connection(
        self, principal: TenantPrincipal, connection_id: UUID, provider_revocation: str
    ) -> Connection | None:
        key = (principal.tenant.tenant_id, connection_id)
        now = self._clock()
        with self._lock:
            connection = self._connections.get(key)
            if connection is None or connection.status not in (
                ConnectionStatus.ACTIVE,
                ConnectionStatus.EXPIRED,
            ):
                return None
            changed = connection.model_copy(
                update={"status": ConnectionStatus.REVOKED, "revoked_at": now, "updated_at": now}
            )
            self._connections[key] = changed
            self._credentials.pop(key, None)
            self._log(
                principal,
                connection_id,
                ConnectionEventType.REVOKED,
                provider_revocation=provider_revocation,
            )
            return changed

    def update_connection(
        self, principal: TenantPrincipal, connection_id: UUID, changes: dict[str, Any]
    ) -> Connection | None:
        key, now = (principal.tenant.tenant_id, connection_id), self._clock()
        with self._lock:
            connection = self._connections.get(key)
            if connection is None or connection.status is ConnectionStatus.REVOKED:
                return None
            fields = {"label", "scopes", "expires_at", "metadata"}
            allowed = {k: v for k, v in changes.items() if k in fields}
            changed = connection.model_copy(update={**allowed, "updated_at": now})
            self._connections[key] = changed
            self._log(principal, connection_id, ConnectionEventType.UPDATED, fields=sorted(allowed))
            if "scopes" in allowed:
                self._log(
                    principal,
                    connection_id,
                    ConnectionEventType.SCOPES_CHANGED,
                    before=list(connection.scopes),
                    after=list(allowed["scopes"]),
                )
            return changed

    def expire_connection(
        self, principal: TenantPrincipal, connection_id: UUID, *, force: bool
    ) -> Connection | None:
        key, now = (principal.tenant.tenant_id, connection_id), self._clock()
        with self._lock:
            connection = self._connections.get(key)
            if connection is None or connection.status is not ConnectionStatus.ACTIVE:
                return None
            if not force and (connection.expires_at is None or connection.expires_at > now):
                return None
            changed = connection.model_copy(
                update={"status": ConnectionStatus.EXPIRED, "updated_at": now}
            )
            self._connections[key] = changed
            self._credentials.pop(key, None)
            self._log(principal, connection_id, ConnectionEventType.EXPIRED, forced=force)
            return changed

    def reconnect_connection(
        self,
        principal: TenantPrincipal,
        connection_id: UUID,
        sealed: SealedSecret,
        expires_at: datetime | None,
    ) -> Connection | None:
        key, now = (principal.tenant.tenant_id, connection_id), self._clock()
        with self._lock:
            connection = self._connections.get(key)
            if connection is None or connection.status is not ConnectionStatus.EXPIRED:
                return None
            changed = connection.model_copy(
                update={
                    "status": ConnectionStatus.ACTIVE,
                    "expires_at": expires_at,
                    "credential_version": connection.credential_version + 1,
                    "updated_at": now,
                }
            )
            self._connections[key] = changed
            self._credentials[key] = sealed
            self._log(
                principal,
                connection_id,
                ConnectionEventType.RECONNECTED,
                version=changed.credential_version,
                expires_at=expires_at.isoformat() if expires_at else None,
            )
            return changed

    def list_events(
        self, principal: TenantPrincipal, connection_id: UUID, limit: int
    ) -> list[ConnectionEvent]:
        tenant = principal.tenant.tenant_id
        rows = [
            e for e in self._events if e.tenant_id == tenant and e.connection_id == connection_id
        ]
        return list(reversed(rows))[:limit]

    def record_refresh_refusal(
        self, principal: TenantPrincipal, connection_id: UUID, credential_version: int
    ) -> None:
        key = (principal.tenant.tenant_id, connection_id)
        with self._lock:
            if key in self._connections:
                self._refusals[key] = max(credential_version, self._refusals.get(key, 0))

    def refused_connections(self, principal: TenantPrincipal) -> set[UUID]:
        tenant = principal.tenant.tenant_id
        with self._lock:
            return {
                connection_id
                for (owner, connection_id), version in self._refusals.items()
                if owner == tenant
                and (c := self._connections[(owner, connection_id)]).status
                is ConnectionStatus.ACTIVE
                and c.credential_version == version
            }

    def connected_account(self, principal: TenantPrincipal, connection_id: UUID) -> str | None:
        for e in self._events:
            if (
                e.tenant_id == principal.tenant.tenant_id
                and e.connection_id == connection_id
                and e.event_type == ConnectionEventType.CREATED
            ):
                return e.detail.get("account")
        return None

    def insert_oauth_state(self, principal: TenantPrincipal, new: NewOAuthState) -> datetime:
        tenant = principal.tenant.tenant_id
        expires = self._clock() + timedelta(seconds=new.ttl_seconds)
        with self._lock:
            if (tenant, new.state_hash) in self._states:
                raise ConflictError
            self._states[(tenant, new.state_hash)] = (
                OAuthState(
                    state_hash=new.state_hash,
                    tenant_id=tenant,
                    user_id=principal.user_id,
                    connector_id=new.connector_id,
                    scopes=list(new.scopes),
                    label=new.label,
                    verifier=new.verifier,
                    expires_at=expires,
                ),
                False,
            )
        return expires

    def consume_oauth_state(self, principal: TenantPrincipal, state_hash: str) -> OAuthState | None:
        key = (principal.tenant.tenant_id, state_hash)
        with self._lock:
            found = self._states.get(key)
            if (
                found is None
                or found[1]
                or found[0].user_id != principal.user_id
                or found[0].expires_at <= self._clock()
            ):
                return None
            self._states[key] = (found[0], True)
            return found[0]

    def add_grant(self, principal: TenantPrincipal, connection_id: UUID, agent_id: UUID) -> Grant:
        tenant = principal.tenant.tenant_id
        with self._lock:
            if (tenant, connection_id, agent_id) in self._grants:
                raise ConflictError
            grant = Grant(
                connection_id=connection_id,
                agent_id=agent_id,
                tenant_id=tenant,
                granted_by=principal.user_id,
                created_at=self._clock(),
            )
            self._grants[(tenant, connection_id, agent_id)] = grant
            self._log(principal, connection_id, ConnectionEventType.GRANTED, agent_id)
            return grant

    def remove_grant(self, principal: TenantPrincipal, connection_id: UUID, agent_id: UUID) -> bool:
        with self._lock:
            removed = self._grants.pop((principal.tenant.tenant_id, connection_id, agent_id), None)
            if removed is not None:
                self._log(principal, connection_id, ConnectionEventType.UNGRANTED, agent_id)
        return removed is not None

    def list_grants(
        self,
        principal: TenantPrincipal,
        *,
        connection_id: UUID | None,
        agent_id: UUID | None,
    ) -> list[Grant]:
        tenant = principal.tenant.tenant_id
        rows = [
            g
            for g in self._grants.values()
            if g.tenant_id == tenant
            and (connection_id is None or g.connection_id == connection_id)
            and (agent_id is None or g.agent_id == agent_id)
        ]
        return sorted(rows, key=lambda g: (g.created_at, str(g.agent_id)))

    def insert_execution(self, principal: TenantPrincipal, new: NewExecution) -> Execution:
        execution = Execution(
            id=new.id or uuid4(),
            tenant_id=principal.tenant.tenant_id,
            tool_id=new.tool_id,
            tool_version=new.tool_version,
            connection_id=new.connection_id,
            agent_id=new.agent_id,
            skill_id=new.skill_id,
            skill_version=new.skill_version,
            task_id=new.task_id,
            status=new.status,
            error_code=new.error_code,
            duration_ms=new.duration_ms,
            input_digest=new.input_digest,
            output_bytes=new.output_bytes,
            created_by=principal.user_id,
            created_at=self._clock(),
        )
        self._executions.append(execution)
        return execution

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
        rows = [
            e
            for e in self._executions
            if e.tenant_id == tenant
            and (tool_id is None or e.tool_id == tool_id)
            and (agent_id is None or e.agent_id == agent_id)
            and (task_id is None or e.task_id == task_id)
            and (connection_id is None or e.connection_id == connection_id)
        ]
        return list(reversed(rows))[:limit]
