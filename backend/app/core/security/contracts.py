"""Phase 2 identity and authorization contracts. FROZEN.

Source of truth: ``docs/PHASE2_CONTRACT.md`` (and, above it, ``docs/DECISIONS.md`` and
``docs/SECURITY_PLAN.md`` AUTH-C1..C10, TEN-C1..C9, CTX-C1..C10, ADM-C1..C7).
Any change needs the project director's written amendment and a new freeze marker
(``contracts/phase2/FREEZE.sha256``); no worker edits this file.

Rules this module encodes:
- No authorization data ever comes from a token claim, header or request body (AUTH-C3, TEN-C2).
  ``VerifiedToken`` therefore has no role, email or metadata field.
- Every Protocol method is synchronous (plain ``def``), matching the Phase 1 database rules.
- A platform admin and a tenant member are different types, so admin power cannot leak into tenant
  routes. The tenant context kind is derived from the principal type, never from a flag.
- Nothing here caches authorization; directories are asked on every request.
- Nothing here imports the database layer.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Literal, Protocol
from uuid import UUID


class TenantRole(StrEnum):
    OWNER = "owner"
    MEMBER = "member"
    VIEWER = "viewer"


class Permission(StrEnum):
    """Closed permission registry. Phase 2 has exactly one permission; later phases extend it."""

    TENANT_READ = "tenant.read"


class AuthFailure(StrEnum):
    """Internal reason categories, for server logs only. Never sent to the client."""

    MISSING = "missing"
    MALFORMED = "malformed"
    SIGNATURE = "signature"
    ALGORITHM = "algorithm"
    ISSUER = "issuer"
    AUDIENCE = "audience"
    EXPIRED = "expired"
    NOT_YET_VALID = "not_yet_valid"
    UNKNOWN_KEY = "unknown_key"
    USER_INVALID = "user_invalid"


@dataclass(frozen=True, slots=True)
class VerifiedToken:
    """The result of verifying an access token. It carries NO authorization data."""

    subject: UUID
    issuer: str
    audience: str
    issued_at: datetime
    expires_at: datetime
    # Opaque authenticator-assurance value, reserved for the later admin-MFA design. Phase 2 never
    # uses it for any decision.
    assurance_level: str | None = None

    def __post_init__(self) -> None:
        if self.issued_at.tzinfo is None or self.expires_at.tzinfo is None:
            raise ValueError("token timestamps must be timezone-aware")


@dataclass(frozen=True, slots=True)
class UserRecord:
    """A user as stored by Nexoro. Read from the database only, never from a token."""

    user_id: UUID
    is_active: bool
    is_platform_admin: bool


@dataclass(frozen=True, slots=True)
class TenantScope:
    """An active membership in a non-suspended tenant, with a known role."""

    tenant_id: UUID
    role: TenantRole


@dataclass(frozen=True, slots=True)
class AuthenticatedUser:
    """An authenticated, active user. Used by routes that are not tenant-scoped."""

    user_id: UUID
    is_platform_admin: bool


@dataclass(frozen=True, slots=True)
class TenantPrincipal:
    """A user acting inside one tenant through an active membership (``/api/v1/client/*``)."""

    user_id: UUID
    tenant: TenantScope

    def context(self) -> "TenantContextRequest":
        return TenantContextRequest(
            kind="tenant", tenant_id=self.tenant.tenant_id, user_id=self.user_id
        )


@dataclass(frozen=True, slots=True)
class AdminPrincipal:
    """A platform administrator on an admin route (``/api/v1/admin/*``).

    There is deliberately no method that builds an ``admin_tenant`` context: acting on one
    tenant's data needs an explicit, audited support authorization that is not designed yet
    (DS-14 in ``docs/PHASE2_CONTRACT.md``). It will be added only by a contract amendment.
    """

    user_id: UUID

    def platform_context(self) -> "TenantContextRequest":
        """Context for the restricted cross-tenant admin functions of DECISIONS S4 only."""
        return TenantContextRequest(kind="platform_admin", tenant_id=None, user_id=self.user_id)


@dataclass(frozen=True, slots=True)
class TenantContextRequest:
    """Input to the signed tenant-context mechanism (DECISIONS S3, built in Stage 1.4).

    Only ``TenantPrincipal.context()`` and ``AdminPrincipal.platform_context()`` may construct
    one (a test enforces this across ``backend/app``). Nothing in Phase 2 signs or sends it.
    """

    kind: Literal["tenant", "admin_tenant", "platform_admin"]
    tenant_id: UUID | None
    user_id: UUID

    def __post_init__(self) -> None:
        needs_tenant = self.kind in ("tenant", "admin_tenant")
        if needs_tenant and self.tenant_id is None:
            raise ValueError(f"context kind {self.kind!r} requires a tenant id")
        if not needs_tenant and self.tenant_id is not None:
            raise ValueError("a platform_admin context carries no tenant id")


# Metadata keys that look like secrets are refused, so credentials cannot reach the audit trail.
_FORBIDDEN_METADATA_KEY_PARTS = (
    "token",
    "secret",
    "password",
    "passwd",
    "credential",
    "authorization",
    "cookie",
    "api_key",
    "apikey",
    "private_key",
    "jwt",
    "signature",
    "hmac",
)


@dataclass(frozen=True, slots=True)
class AuditEvent:
    """One audit record (columns of ``audit_logs``). Metadata holds non-secret summaries only."""

    action: str
    actor_type: Literal["user", "agent", "system"]
    actor_id: UUID | None
    tenant_id: UUID | None
    target_type: str | None
    target_id: str | None
    request_id: str | None
    ip: str | None
    metadata: Mapping[str, str | int | bool]

    def __post_init__(self) -> None:
        for key in self.metadata:
            lowered = key.lower()
            if any(part in lowered for part in _FORBIDDEN_METADATA_KEY_PARTS):
                raise ValueError("audit metadata keys must not look like secrets")


class TokenVerifier(Protocol):
    def verify(self, token: str) -> VerifiedToken:
        """Verify a raw access token (no ``Bearer`` prefix). Raises ``AuthenticationError``."""
        ...


class UserDirectory(Protocol):
    def get_active(self, user_id: UUID) -> UserRecord | None:
        """The user, or None if missing OR inactive. Asked on every request; never cached."""
        ...


class MembershipDirectory(Protocol):
    def resolve(self, user_id: UUID, tenant_id: UUID) -> TenantScope | None:
        """None if there is no membership, it is not active, the tenant is suspended, or the
        role is unknown. Asked on every request; never cached."""
        ...

    def list_active(self, user_id: UUID) -> Sequence[TenantScope]:
        """The user's own active memberships in non-suspended tenants (same filtering)."""
        ...


class AuditSink(Protocol):
    def record(self, event: AuditEvent) -> None: ...


class AuthenticationError(Exception):
    """Token or user failure. Maps to 401. Carries a category for logs, never the token."""

    def __init__(self, category: AuthFailure) -> None:
        super().__init__("authentication failed")
        self.category = category


class PermissionDeniedError(Exception):
    """The caller is authenticated but lacks the permission or the admin flag. Maps to 403."""


class TenantNotFoundError(Exception):
    """Non-member, inactive membership, suspended tenant or nonexistent tenant. Maps to 404."""


@dataclass(frozen=True, slots=True)
class ErrorResponse:
    status_code: int
    detail: str
    headers: Mapping[str, str]


# Identical bodies for every route, so a response never reveals which check failed.
ERROR_RESPONSES: Mapping[type[Exception], ErrorResponse] = MappingProxyType(
    {
        AuthenticationError: ErrorResponse(
            401, "Not authenticated", MappingProxyType({"WWW-Authenticate": "Bearer"})
        ),
        PermissionDeniedError: ErrorResponse(403, "Forbidden", MappingProxyType({})),
        TenantNotFoundError: ErrorResponse(404, "Not Found", MappingProxyType({})),
    }
)
