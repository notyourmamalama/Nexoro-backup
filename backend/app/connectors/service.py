"""Connections for an authorized tenant principal: OAuth connect, status, revoke and rotate.

Authorization follows the existing role convention: the connector and tool CATALOG is readable by
every member; connections and executions are managed by owners and members (viewers get 403). A
connection's credentials can be revoked or rotated only by the member who connected it or by a
tenant owner. A missing record and a record of another tenant are the same answer (404).

OAuth follows SEC-C6: the ``state`` is random, only its hash is stored, bound to tenant, user,
connector and scopes, single use and short lived; PKCE (S256) is always used; the redirect URI is
fixed by configuration (the caller cannot supply one); the requested scopes must be offered by the
connector, and the granted scopes must be a non-empty subset of what was requested. The callback is
a POST by the already-authenticated user (the SPA forwards ``state`` and ``code``): there is no
unauthenticated callback route, so a code can only ever be completed by the user who started it.

Tokens exist in plaintext only inside this class while a call is being made. They are sealed with
AES-GCM bound to tenant and connection before they are stored, never returned, never logged.
"""

import hashlib
import json
import logging
import secrets
from base64 import urlsafe_b64encode
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from app.agents.repository import AgentRepository
from app.agents.service import MANAGE_ROLES
from app.comms.webhook import delivery_url
from app.connectors.crypto import CredentialCipher, CredentialError, SealedSecret
from app.connectors.models import (
    AuthType,
    Connection,
    ConnectionEvent,
    ConnectionOut,
    ConnectionStatus,
    ConnectionUpdate,
    ConnectorOut,
    Execution,
    Grant,
    OAuthComplete,
    OAuthStart,
    OAuthStartOut,
    ToolDefinition,
    ToolOut,
    check_metadata,
)
from app.connectors.provider import (
    REFRESH_REFUSALS,
    ApiKeyProvider,
    IdentityProvider,
    Provider,
    ProviderError,
    TokenSet,
    ToolRegistry,
)
from app.connectors.repository import ConnectorRepository, NewConnection, NewOAuthState
from app.core.security.contracts import (
    PermissionDeniedError,
    TenantNotFoundError,
    TenantPrincipal,
    TenantRole,
)
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.core.security.service_identity import ServicePrincipal
from app.skills.errors import AccountError, ConflictError, InvalidReferenceError, UpstreamError

logger = logging.getLogger("nexoro.connectors")

STATE_TTL_SECONDS = 600
REFRESH_MARGIN = timedelta(seconds=60)
_CONNECTION = "connection"
_OAUTH_STATE = "oauth_state"


def connection_out(connection: Connection, refused: set[UUID] | None = None) -> ConnectionOut:
    return ConnectionOut(
        needs_reauthorisation=None if refused is None else connection.id in refused,
        id=connection.id,
        connector_id=connection.connector_id,
        label=connection.label,
        auth_type=connection.auth_type,
        status=connection.status,
        scopes=connection.scopes,
        owner_id=connection.created_by,
        created_at=connection.created_at,
        updated_at=connection.updated_at,
        revoked_at=connection.revoked_at,
        credential_version=connection.credential_version,
        expires_at=connection.expires_at,
        metadata=connection.metadata,
    )


def tool_out(tool: ToolDefinition) -> ToolOut:
    return ToolOut(
        id=tool.id,
        name=tool.name,
        description=tool.description,
        connector_id=tool.connector_id,
        version=tool.version,
        input_schema=tool.input_schema,
        output_schema=tool.output_schema,
        required_scopes=list(tool.required_scopes),
        risk=tool.risk,
        enabled=tool.enabled,
    )


def _not_configured() -> InfrastructureUnavailableError:
    return InfrastructureUnavailableError(InfrastructureReason.CONNECTOR_NOT_CONFIGURED)


def _check_signing_secret(provider: object, signing_secret: str | None) -> None:
    """Required exactly when the provider's owner configures it themselves, refused otherwise."""
    if getattr(provider, "owner_supplies_webhook_secret", False) != (signing_secret is not None):
        raise InvalidReferenceError


def prepare_api_key(
    registry: ToolRegistry,
    cipher: CredentialCipher | None,
    clock: Callable[[], datetime],
    tenant_id: UUID,
    connector_id: str,
    label: str,
    api_key: str,
    webhook_base_url: str | None = None,
    expires_at: datetime | None = None,
    metadata: dict[str, str] | None = None,
    signing_secret: str | None = None,
) -> tuple[NewConnection, SealedSecret]:
    """Check the key at the provider, optionally subscribe to inbound events, and seal it bound
    to the tenant and the new connection id. Writes nothing: the caller stores the result (the
    owner's own request, or a staff action through its audited database function)."""
    if cipher is None:
        raise _not_configured()  # fail closed: no key, no credentials
    if expires_at is not None and expires_at <= clock():
        raise InvalidReferenceError
    safe_metadata = check_metadata(metadata or {})
    provider = registry.provider(connector_id)
    if (
        provider is None
        or provider.spec.auth_type is not AuthType.API_KEY
        or not isinstance(provider, ApiKeyProvider)
    ):
        raise ConflictError
    _check_signing_secret(provider, signing_secret)
    connection_id = uuid4()
    try:
        provider.validate_key(api_key)
        secret = (
            provider.register_webhook(
                api_key,
                delivery_url(webhook_base_url, tenant_id, connection_id, provider),
            )
            if webhook_base_url and signing_secret is None
            else signing_secret
        )
    except ProviderError as error:
        logger.warning("api key connection failed (%s)", error.code)
        raise UpstreamError from None
    sealed = cipher.seal(
        json.dumps(
            {
                "access_token": api_key,
                "refresh_token": None,
                "expires_at": None,
                "webhook_secret": secret,
            }
        ).encode(),
        purpose=_CONNECTION,
        tenant_id=tenant_id,
        record_id=str(connection_id),
    )
    scopes = sorted(provider.spec.scopes)
    return (
        NewConnection(
            connection_id,
            connector_id,
            label,
            AuthType.API_KEY,
            scopes,
            expires_at,
            safe_metadata,
        ),
        sealed,
    )


class ConnectionService:
    def __init__(
        self,
        repository: ConnectorRepository,
        registry: ToolRegistry,
        cipher: CredentialCipher | None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        *,
        agents: AgentRepository,
    ) -> None:
        self._agents = agents
        self._repo = repository
        self._registry = registry
        self._cipher = cipher
        self._clock = clock

    # ------------------------------------------------------------------ checks

    @staticmethod
    def _require_manage(principal: TenantPrincipal) -> None:
        if principal.tenant.role not in MANAGE_ROLES:
            raise PermissionDeniedError

    def _sealing(self) -> CredentialCipher:
        if self._cipher is None:
            raise _not_configured()  # fail closed: no key, no credentials
        return self._cipher

    def _connection(self, principal: TenantPrincipal, connection_id: UUID) -> Connection:
        found = self._repo.get_connection(principal, connection_id)
        if found is None:
            raise TenantNotFoundError
        return self.refresh_status(principal, found)

    def refresh_status(self, principal: TenantPrincipal, connection: Connection) -> Connection:
        """A connection whose time has come is EXPIRED now: the status is persisted (credentials
        wiped, ``expired`` event recorded) and the current row returned."""
        if (
            connection.status is ConnectionStatus.ACTIVE
            and connection.expires_at is not None
            and connection.expires_at <= self._clock()
        ):
            expired = self._repo.expire_connection(principal, connection.id, force=False)
            return expired or self._repo.get_connection(principal, connection.id) or connection
        return connection

    def is_live(self, connection: Connection) -> bool:
        """READ-ONLY: usable now. Unlike ``refresh_status`` it never persists an expiry (it
        writes nothing), so a viewer-only service read can use it; a connection whose time has
        come is simply not live."""
        return connection.status is ConnectionStatus.ACTIVE and (
            connection.expires_at is None or connection.expires_at > self._clock()
        )

    @staticmethod
    def _require_owner_or_creator(principal: TenantPrincipal, connection: Connection) -> None:
        if (
            principal.tenant.role is not TenantRole.OWNER
            and connection.created_by != principal.user_id
        ):
            raise PermissionDeniedError

    def _provider(self, connector_id: str) -> Provider:
        provider = self._registry.provider(connector_id)
        if provider is None:
            raise TenantNotFoundError
        return provider

    # ------------------------------------------------------------------ catalog

    def connectors(self) -> list[ConnectorOut]:
        return [
            ConnectorOut(
                id=p.spec.id,
                name=p.spec.name,
                description=p.spec.description,
                auth_type=p.spec.auth_type,
                scopes=p.spec.scopes,
                configured=p.configured,
            )
            for p in self._registry.providers()
        ]

    def tools(self, connector_id: str | None = None) -> list[ToolDefinition]:
        return self._registry.tools(connector_id)

    def tool(self, tool_id: str) -> ToolDefinition:
        found = self._registry.tool(tool_id)
        if found is None:
            raise TenantNotFoundError
        return found

    # ------------------------------------------------------------------ connect

    def start_oauth(self, principal: TenantPrincipal, data: OAuthStart) -> OAuthStartOut:
        self._require_manage(principal)
        provider = self._provider(data.connector_id)
        scopes = sorted(set(data.scopes))
        label = data.label
        if data.connection_id is not None:
            target = self._reconnectable(principal, data.connection_id, data.connector_id)
            scopes, label = sorted(target.scopes), target.label
        if not set(scopes) <= set(provider.spec.scopes):
            raise InvalidReferenceError  # a scope the connector never offers
        cipher = self._sealing()
        if not provider.configured:
            raise _not_configured()
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        state_hash = hashlib.sha256(state.encode()).hexdigest()
        challenge = (
            urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        )
        # the reconnect target travels sealed with the verifier: bound to this state, not the caller
        secret = verifier if data.connection_id is None else f"{verifier} {data.connection_id}"
        sealed = cipher.seal(
            secret.encode(),
            purpose=_OAUTH_STATE,
            tenant_id=principal.tenant.tenant_id,
            record_id=state_hash,
        )
        expires = self._repo.insert_oauth_state(
            principal,
            NewOAuthState(state_hash, data.connector_id, scopes, label, sealed, STATE_TTL_SECONDS),
        )
        url = provider.authorization_url(state=state, code_challenge=challenge, scopes=scopes)
        return OAuthStartOut(authorization_url=url, expires_at=expires)

    def complete_oauth(self, principal: TenantPrincipal, data: OAuthComplete) -> Connection:
        self._require_manage(principal)
        cipher = self._sealing()
        state_hash = hashlib.sha256(data.state.encode()).hexdigest()
        state = self._repo.consume_oauth_state(principal, state_hash)
        if state is None:
            raise ConflictError  # replayed, expired, forged, or another user's or tenant's state
        provider = self._registry.provider(state.connector_id)
        if provider is None:
            raise ConflictError
        try:
            secret = cipher.open(
                state.verifier,
                purpose=_OAUTH_STATE,
                tenant_id=principal.tenant.tenant_id,
                record_id=state_hash,
            ).decode()
            verifier, _, target = secret.partition(" ")
            if target:  # checked again BEFORE the exchange, so no token is obtained for nothing
                self._reconnectable(principal, UUID(target), state.connector_id)
            tokens = provider.exchange_code(data.code, verifier)
        except (CredentialError, ProviderError) as error:
            logger.warning("oauth exchange failed (%s)", getattr(error, "code", "credential"))
            raise UpstreamError from None
        granted = sorted(set(tokens.scopes))
        if not granted or not set(granted) <= set(state.scopes) or not tokens.refresh_token:
            self._discard(principal, state.connector_id, provider, tokens)
            raise InvalidReferenceError  # nothing usable was granted: do not keep the account
        if target:
            if granted != sorted(state.scopes):  # the row's scopes must stay true
                self._discard(principal, state.connector_id, provider, tokens)
                raise InvalidReferenceError
            # Nothing is stored and nothing is revoked on a refusal: revoking a grant for another
            # account could end that account's other connections.
            expected = self._expected_account(
                principal, self._connection(principal, UUID(target)), provider
            )
            if expected is None:
                raise AccountError("account_unknown")
            account = self._account(principal, state.connector_id, provider, tokens.access_token)
            if account is None:
                raise AccountError("account_unavailable")
            if account != expected:
                raise AccountError("account_mismatch")
            sealed = self._seal(cipher, principal.tenant.tenant_id, UUID(target), tokens)
            current = self._connection(principal, UUID(target))
            if current.status is ConnectionStatus.ACTIVE:
                revived = self._repo.replace_credential(
                    principal, current.id, sealed, current.credential_version
                )
            else:
                revived = self._repo.reconnect_connection(principal, current.id, sealed, None)
            if revived is None:
                self._discard(principal, state.connector_id, provider, tokens)
                raise ConflictError  # revived or revoked meanwhile
            return revived
        connection_id = uuid4()
        sealed = self._seal(cipher, principal.tenant.tenant_id, connection_id, tokens)
        return self._repo.insert_connection(
            principal,
            NewConnection(
                connection_id,
                state.connector_id,
                state.label,
                AuthType.OAUTH2,
                granted,
                account=self._account(principal, state.connector_id, provider, tokens.access_token),
            ),
            sealed,
        )

    def _reconnectable(
        self, principal: TenantPrincipal, connection_id: UUID, connector_id: str
    ) -> Connection:
        """An OAuth connection of this tenant, expired or active, that this person may reauthorise.
        An active one may be refusing refreshes; nothing about it changes until sign-in succeeds."""
        connection = self._connection(principal, connection_id)
        self._require_owner_or_creator(principal, connection)
        connection = self.refresh_status(principal, connection)  # a lapsed one is expired
        if (
            connection.status is ConnectionStatus.REVOKED
            or connection.auth_type is not AuthType.OAUTH2
            or connection.connector_id != connector_id
        ):
            raise ConflictError
        return connection

    # ------------------------------------------------------------------ API-key connections

    def connect_api_key(
        self,
        principal: TenantPrincipal,
        connector_id: str,
        label: str,
        api_key: str,
        webhook_base_url: str | None = None,
        expires_at: datetime | None = None,
        metadata: dict[str, str] | None = None,
        signing_secret: str | None = None,
    ) -> Connection:
        """Connect a provider whose credential is an API key the tenant owns (agent mail). Only an
        owner enters a credential. The key is checked at the provider, optionally subscribed to
        inbound events, and sealed exactly like an OAuth token (bound to tenant and connection).
        Nothing here returns, logs or stores the key in plaintext."""
        if principal.tenant.role is not TenantRole.OWNER:
            raise PermissionDeniedError
        new, sealed = prepare_api_key(
            self._registry,
            self._cipher,
            self._clock,
            principal.tenant.tenant_id,
            connector_id,
            label,
            api_key,
            webhook_base_url,
            expires_at,
            metadata,
            signing_secret,
        )
        return self._repo.insert_connection(principal, new, sealed)

    def webhook_secret(self, principal: TenantPrincipal, connection: Connection) -> str:
        """The signing secret of the connection's inbound webhook (opened only to verify one)."""
        secret = self._open(principal, connection).get("webhook_secret")
        if not isinstance(secret, str) or not secret:
            raise CredentialError
        return secret

    def set_webhook_secret(
        self, principal: TenantPrincipal, connection: Connection, secret: str
    ) -> None:
        """Seal a webhook secret obtained AFTER connecting (owner only). The key stays as it was."""
        if principal.tenant.role is not TenantRole.OWNER:
            raise PermissionDeniedError
        cipher = self._sealing()
        stored = self._repo.get_credential(principal, connection.id)
        if stored is None:
            raise CredentialError
        data = {**self._open(principal, connection), "webhook_secret": secret}
        sealed = cipher.seal(
            json.dumps(data).encode(),
            purpose=_CONNECTION,
            tenant_id=principal.tenant.tenant_id,
            record_id=str(connection.id),
        )
        if self._repo.replace_credential(principal, connection.id, sealed, stored[1]) is None:
            raise ConflictError  # changed or revoked meanwhile

    # ------------------------------------------------------------------ lifecycle

    def update(
        self, principal: TenantPrincipal, connection_id: UUID, data: ConnectionUpdate
    ) -> Connection:
        """Change a connection's label, metadata, expiry or scopes (scopes can only NARROW). The
        owner of the tenant or the member who connected it; an expired connection takes only a label
        or metadata (its time and scopes come back with a reconnect)."""
        self._require_manage(principal)
        connection = self._connection(principal, connection_id)
        self._require_owner_or_creator(principal, connection)
        if connection.status is ConnectionStatus.REVOKED:
            raise ConflictError
        changes: dict[str, Any] = {}
        if data.label is not None:
            changes["label"] = data.label
        if data.metadata is not None:
            changes["metadata"] = data.metadata
        if data.scopes is not None:
            if not set(data.scopes) <= set(connection.scopes):
                raise InvalidReferenceError  # a connection can only lose scopes, never gain them
            changes["scopes"] = sorted(set(data.scopes))
        if "expires_at" in data.model_fields_set:
            if data.expires_at is not None and data.expires_at <= self._clock():
                raise InvalidReferenceError
            changes["expires_at"] = data.expires_at
        if connection.status is ConnectionStatus.EXPIRED and set(changes) - {"label", "metadata"}:
            raise ConflictError
        updated = self._repo.update_connection(principal, connection_id, changes)
        if updated is None:
            raise ConflictError
        return updated

    def expire(self, principal: TenantPrincipal, connection_id: UUID) -> Connection:
        """Expire a connection NOW (credentials wiped; revive only by reconnecting)."""
        self._require_manage(principal)
        connection = self._connection(principal, connection_id)
        self._require_owner_or_creator(principal, connection)
        expired = self._repo.expire_connection(principal, connection_id, force=True)
        if expired is None:
            raise ConflictError  # not active
        return expired

    def reconnect_api_key(
        self,
        principal: TenantPrincipal,
        connection_id: UUID,
        api_key: str,
        expires_at: datetime | None = None,
        webhook_base_url: str | None = None,
        signing_secret: str | None = None,
    ) -> Connection:
        """Revive an EXPIRED API-key connection with NEW credentials (an owner only, like any
        credential entry). Its agent grants and history are kept; the old secret is gone."""
        if principal.tenant.role is not TenantRole.OWNER:
            raise PermissionDeniedError
        cipher = self._sealing()
        connection = self._connection(principal, connection_id)
        provider = self._registry.provider(connection.connector_id)
        if (
            connection.status is not ConnectionStatus.EXPIRED
            or connection.auth_type is not AuthType.API_KEY
            or provider is None
            or not isinstance(provider, ApiKeyProvider)
            or (expires_at is not None and expires_at <= self._clock())
        ):
            raise ConflictError
        _check_signing_secret(provider, signing_secret)
        try:
            provider.validate_key(api_key)
            secret = (
                provider.register_webhook(
                    api_key,
                    delivery_url(
                        webhook_base_url, principal.tenant.tenant_id, connection_id, provider
                    ),
                )
                if webhook_base_url and signing_secret is None
                else signing_secret
            )
        except ProviderError as error:
            logger.warning("api key reconnection failed (%s)", error.code)
            raise UpstreamError from None
        sealed = cipher.seal(
            json.dumps(
                {
                    "access_token": api_key,
                    "refresh_token": None,
                    "expires_at": None,
                    "webhook_secret": secret,
                }
            ).encode(),
            purpose=_CONNECTION,
            tenant_id=principal.tenant.tenant_id,
            record_id=str(connection_id),
        )
        revived = self._repo.reconnect_connection(principal, connection_id, sealed, expires_at)
        if revived is None:
            raise ConflictError  # revived or revoked meanwhile
        return revived

    def events(
        self, principal: TenantPrincipal, connection_id: UUID, limit: int = 50
    ) -> list[ConnectionEvent]:
        self._require_manage(principal)
        self._connection(principal, connection_id)  # 404 across tenants
        return self._repo.list_events(principal, connection_id, min(max(limit, 1), 200))

    # ------------------------------------------------------------------ read

    def get(self, principal: TenantPrincipal, connection_id: UUID) -> Connection:
        self._require_manage(principal)
        return self._connection(principal, connection_id)

    def get_for_service(self, service: ServicePrincipal, connection_id: UUID) -> Connection:
        """S4-T21: the connection RECORD (never a secret) for a verified service identity's own
        tenant, so the scheduled mailbox pull can check it is active. Read-only; another tenant's
        looks absent (row-level security)."""
        if not isinstance(service, ServicePrincipal):
            raise TypeError("a verified service identity is required")
        return self._connection(service.principal, connection_id)

    def list_connections(
        self,
        principal: TenantPrincipal,
        *,
        status: ConnectionStatus | None = None,
        connector_id: str | None = None,
        limit: int = 50,
    ) -> list[Connection]:
        self._require_manage(principal)
        rows = self._repo.list_connections(
            principal, status=None, connector_id=connector_id, limit=limit
        )
        fresh = [self.refresh_status(principal, c) for c in rows]  # persists any expiry now due
        return [c for c in fresh if status is None or c.status is status]

    def executions(
        self,
        principal: TenantPrincipal,
        *,
        tool_id: str | None = None,
        agent_id: UUID | None = None,
        task_id: UUID | None = None,
        connection_id: UUID | None = None,
        limit: int = 50,
    ) -> list[Execution]:
        self._require_manage(principal)
        return self._repo.list_executions(
            principal,
            tool_id=tool_id,
            agent_id=agent_id,
            task_id=task_id,
            connection_id=connection_id,
            limit=limit,
        )

    # ------------------------------------------------------------------ per-agent grants

    def grant(self, principal: TenantPrincipal, connection_id: UUID, agent_id: UUID) -> Grant:
        """Let one agent of this tenant use this connection (SEC-T6). Deny by default: without a
        grant the executor refuses, whatever the scopes. Only the creator or an owner may grant."""
        self._require_manage(principal)
        connection = self._connection(principal, connection_id)
        self._require_owner_or_creator(principal, connection)
        if connection.status is not ConnectionStatus.ACTIVE:
            raise ConflictError  # nothing new may be allowed on a revoked connection
        if self._agents.get(principal, agent_id) is None:
            raise TenantNotFoundError
        return self._repo.add_grant(principal, connection_id, agent_id)

    def ungrant(self, principal: TenantPrincipal, connection_id: UUID, agent_id: UUID) -> None:
        """Takes effect at the agent's next call: the executor reads grants on every invocation.
        Allowed on a revoked connection too, to tidy up."""
        self._require_manage(principal)
        connection = self._connection(principal, connection_id)
        self._require_owner_or_creator(principal, connection)
        if not self._repo.remove_grant(principal, connection_id, agent_id):
            raise TenantNotFoundError

    def grants(self, principal: TenantPrincipal, connection_id: UUID) -> list[Grant]:
        self._require_manage(principal)
        self._connection(principal, connection_id)
        return self._repo.list_grants(principal, connection_id=connection_id, agent_id=None)

    # ------------------------------------------------------------------ revoke and rotate

    def revoke(self, principal: TenantPrincipal, connection_id: UUID) -> Connection:
        """Disconnect: tell the provider (best effort), then wipe the credentials for good. The
        ``revoked`` event records whether the provider CONFIRMED it. Only an OAuth grant the
        provider accepted a revocation for is confirmed: an API key stays valid at its provider
        until its owner deletes it, and an expired connection has no credential left to send."""
        self._require_manage(principal)
        connection = self._connection(principal, connection_id)
        self._require_owner_or_creator(principal, connection)
        if connection.status not in (ConnectionStatus.ACTIVE, ConnectionStatus.EXPIRED):
            raise ConflictError
        provider = self._registry.provider(connection.connector_id)
        confirmed = False
        # Google ends the whole grant for an account, so a sibling that may be on it keeps it.
        shared = connection.auth_type is AuthType.OAUTH2 and self._may_share_account(
            principal, connection
        )
        if provider is not None and self._cipher is not None and not shared:
            try:
                credentials = self._open(principal, connection)
                provider.revoke(credentials.get("refresh_token") or credentials["access_token"])
                confirmed = connection.auth_type is AuthType.OAUTH2
            except (CredentialError, ProviderError, KeyError):
                logger.warning("provider revocation not confirmed")  # the local wipe still happens
        outcome = "shared" if shared else "confirmed" if confirmed else "unconfirmed"
        revoked = self._repo.revoke_connection(principal, connection_id, outcome)
        if revoked is None:
            raise ConflictError  # revoked meanwhile
        return revoked

    def rotate(self, principal: TenantPrincipal, connection_id: UUID) -> Connection:
        """Get fresh tokens from the provider and re-seal them under the ACTIVE key. Also the way
        a credential sealed with a retired key moves to the current one."""
        self._require_manage(principal)
        connection = self._connection(principal, connection_id)
        self._require_owner_or_creator(principal, connection)
        if connection.status is not ConnectionStatus.ACTIVE:
            raise ConflictError
        self._sealing()
        try:
            return self._refresh(principal, connection)
        except (CredentialError, ProviderError):
            raise UpstreamError from None

    def access_token(self, principal: TenantPrincipal, connection: Connection) -> str:
        """A valid access token for one call (refreshed and re-sealed when about to expire).
        Raises ``CredentialError`` or ``ProviderError`` (fixed codes only)."""
        connection = self.refresh_status(principal, connection)
        if connection.status is not ConnectionStatus.ACTIVE:
            raise CredentialError  # revoked or expired: no credential is opened, ever
        credentials = self._open(principal, connection)
        expires = credentials.get("expires_at")
        if expires and datetime.fromisoformat(expires) - self._clock() <= REFRESH_MARGIN:
            self._refresh(principal, connection)
            credentials = self._open(principal, self._connection(principal, connection.id))
        return str(credentials["access_token"])

    # ------------------------------------------------------------------ internals

    def _seal(
        self, cipher: CredentialCipher, tenant_id: UUID, connection_id: UUID, tokens: TokenSet
    ) -> SealedSecret:
        blob = {
            "access_token": tokens.access_token,
            "refresh_token": tokens.refresh_token,
            "expires_at": tokens.expires_at.isoformat() if tokens.expires_at else None,
        }
        return cipher.seal(
            json.dumps(blob).encode(),
            purpose=_CONNECTION,
            tenant_id=tenant_id,
            record_id=str(connection_id),
        )

    def _open(self, principal: TenantPrincipal, connection: Connection) -> dict[str, Any]:
        stored = self._repo.get_credential(principal, connection.id)
        if stored is None or self._cipher is None:
            raise CredentialError
        plaintext = self._cipher.open(
            stored[0],
            purpose=_CONNECTION,
            tenant_id=principal.tenant.tenant_id,
            record_id=str(connection.id),
        )
        try:
            data = json.loads(plaintext)
        except ValueError:
            raise CredentialError from None
        if not isinstance(data, dict) or not isinstance(data.get("access_token"), str):
            raise CredentialError
        return data

    def _refresh(self, principal: TenantPrincipal, connection: Connection) -> Connection:
        cipher = self._sealing()
        provider = self._provider(connection.connector_id)
        stored = self._repo.get_credential(principal, connection.id)
        if stored is None:
            raise CredentialError
        refresh_token = self._open(principal, connection).get("refresh_token")
        if not isinstance(refresh_token, str):
            raise CredentialError
        try:
            tokens = provider.refresh(refresh_token)
        except ProviderError as error:
            if error.code in REFRESH_REFUSALS:
                # the version read BEFORE the credential: a newer one is never marked by mistake
                self._note_refusal(principal, connection.id, stored[1])
            raise
        sealed = self._seal(cipher, principal.tenant.tenant_id, connection.id, tokens)
        updated = self._repo.replace_credential(principal, connection.id, sealed, stored[1])
        if updated is None:  # another request refreshed first, or the connection was revoked
            current = self._repo.get_connection(principal, connection.id)
            if current is None or current.status is not ConnectionStatus.ACTIVE:
                raise CredentialError
            return current
        return updated

    def _note_refusal(
        self, principal: TenantPrincipal, connection_id: UUID, credential_version: int
    ) -> None:
        try:
            self._repo.record_refresh_refusal(principal, connection_id, credential_version)
        except InfrastructureUnavailableError:
            logger.warning("refresh refusal not recorded")  # the refusal itself is still raised

    def refused_connections(self, principal: TenantPrincipal) -> set[UUID] | None:
        """Which connections need reauthorisation, for a caller who may already list them. None if
        that cannot be read (for example before ``rr1_0001`` is applied): unknown, not healthy."""
        try:
            return self._repo.refused_connections(principal)
        except InfrastructureUnavailableError:
            logger.warning("refresh refusals not readable")
            return None

    def _account(
        self,
        principal: TenantPrincipal,
        connector_id: str,
        provider: Provider,
        access_token: str,
    ) -> str | None:
        """A fingerprint of the account the PROVIDER says this token belongs to (never the address
        itself: the audit trail cannot be erased). None if it cannot or will not say."""
        if not isinstance(provider, IdentityProvider):
            return None
        try:
            identity = provider.account_identity(access_token)
        except ProviderError as error:
            logger.warning("account lookup failed (%s)", error.code)
            return None
        return hashlib.sha256(
            f"{principal.tenant.tenant_id}|{connector_id}|{identity}".encode()
        ).hexdigest()

    def _expected_account(
        self, principal: TenantPrincipal, connection: Connection, provider: Provider
    ) -> str | None:
        """The account a reconnect must match: recorded when first connected, else (an older
        connection that is still active) asked with the credential it holds now. Writes nothing."""
        recorded = self._repo.connected_account(principal, connection.id)
        if recorded is not None or connection.status is not ConnectionStatus.ACTIVE:
            return recorded
        try:
            credentials = self._open(principal, connection)
            token = str(credentials["access_token"])
            expires = credentials.get("expires_at")
            if expires and datetime.fromisoformat(expires) - self._clock() <= REFRESH_MARGIN:
                token = provider.refresh(str(credentials.get("refresh_token"))).access_token
        except (CredentialError, ProviderError):
            return None
        return self._account(principal, connection.connector_id, provider, token)

    def _may_share_account(self, principal: TenantPrincipal, connection: Connection) -> bool:
        """Whether another ACTIVE connection of this workspace is, or may be, on the same provider
        account. Unknown counts as shared. Other workspaces cannot be seen from here."""
        others = [
            c
            for c in self._repo.list_connections(
                principal,
                status=ConnectionStatus.ACTIVE,
                connector_id=connection.connector_id,
                limit=200,
            )
            if c.id != connection.id and c.auth_type is AuthType.OAUTH2
        ]
        if not others:
            return False
        mine = self._repo.connected_account(principal, connection.id)
        return mine is None or any(
            self._repo.connected_account(principal, c.id) in (None, mine) for c in others
        )

    def _discard(
        self,
        principal: TenantPrincipal,
        connector_id: str,
        provider: Provider,
        tokens: TokenSet,
    ) -> None:
        """Give back tokens that will not be kept, unless doing so could end a live connection."""
        if self._repo.list_connections(
            principal, status=ConnectionStatus.ACTIVE, connector_id=connector_id, limit=1
        ):
            return
        try:
            provider.revoke(tokens.refresh_token or tokens.access_token)
        except ProviderError:
            logger.warning("provider revocation not confirmed")
