"""Authentication and authorization dependencies (plain synchronous ``def``).

Order of checks, always the same: authenticate (401), then for client routes resolve the
membership (404), then check the permission (403). Nothing about authorization comes from a token
claim, a header other than ``Authorization``, a query value or a request body. The directories are
asked on EVERY request and nothing is cached, so removal or suspension applies on the next request.

The provider functions below fail closed: an app with no configured directories denies everything.
Tests (and, at integration, the real wiring) replace them through ``app.dependency_overrides``.
"""

import re
from collections.abc import Mapping
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request, Response
from fastapi import Path as PathParam

from app.core.security.contracts import (
    AdminPrincipal,
    AuditEvent,
    AuditSink,
    AuthenticatedUser,
    AuthenticationError,
    AuthFailure,
    MembershipDirectory,
    Permission,
    PermissionDeniedError,
    TenantNotFoundError,
    TenantPrincipal,
    TenantRole,
    TenantScope,
    TokenVerifier,
    UserDirectory,
    UserRecord,
    VerifiedToken,
)
from app.policy import ROLE_PERMISSIONS, is_permitted

# ---------------------------------------------------------------- fail-closed default providers

_MAX_TOKEN_LENGTH = 8192
# RFC 6750 b64token: letters, digits and - . _ ~ + / with optional trailing "=".
_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9\-._~+/]+=*")


class _UnconfiguredTokenVerifier:
    def verify(self, token: str) -> VerifiedToken:
        raise AuthenticationError(AuthFailure.UNKNOWN_KEY)


class _UnconfiguredUserDirectory:
    def get_active(self, user_id: UUID) -> UserRecord | None:
        return None


class _UnconfiguredMembershipDirectory:
    def resolve(self, user_id: UUID, tenant_id: UUID) -> TenantScope | None:
        return None

    def list_active(self, user_id: UUID) -> tuple[TenantScope, ...]:
        return ()


class _UnconfiguredAuditSink:
    def record(self, event: AuditEvent) -> None:
        raise RuntimeError("audit sink is not configured")


def get_token_verifier() -> TokenVerifier:
    return _UnconfiguredTokenVerifier()


def get_user_directory() -> UserDirectory:
    return _UnconfiguredUserDirectory()


def get_membership_directory() -> MembershipDirectory:
    return _UnconfiguredMembershipDirectory()


def get_audit_sink() -> AuditSink:
    return _UnconfiguredAuditSink()


def get_role_permissions() -> Mapping[TenantRole, frozenset[Permission]]:
    """The role table. A provider only so tests can supply a second permission registry."""
    return ROLE_PERMISSIONS


# ---------------------------------------------------------------- responses


def no_store(response: Response) -> None:
    """Router dependency: identity and authorization answers must never be cached."""
    response.headers["Cache-Control"] = "no-store"


# ---------------------------------------------------------------- authentication


def bearer_token(request: Request) -> str:
    """Extract the single bearer token from the ``Authorization`` header.

    Reads the raw header (not a FastAPI security helper) so a missing header is always a 401 from
    our own handler. Scheme ``Bearer`` is case-insensitive and exactly one token must follow.
    """
    values = request.headers.getlist("authorization")
    if not values or not "".join(values).strip():
        raise AuthenticationError(AuthFailure.MISSING)
    if len(values) != 1:
        raise AuthenticationError(AuthFailure.MALFORMED)
    parts = values[0].split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise AuthenticationError(AuthFailure.MALFORMED)
    token = parts[1]
    if len(token) > _MAX_TOKEN_LENGTH or _TOKEN_PATTERN.fullmatch(token) is None:
        raise AuthenticationError(AuthFailure.MALFORMED)
    return token


def current_user(
    token: Annotated[str, Depends(bearer_token)],
    verifier: Annotated[TokenVerifier, Depends(get_token_verifier)],
    users: Annotated[UserDirectory, Depends(get_user_directory)],
) -> AuthenticatedUser:
    """An authenticated, active user. Admin status comes from the stored user record only."""
    verified = verifier.verify(token)
    record = users.get_active(verified.subject)
    if record is None or not record.is_active or record.user_id != verified.subject:
        raise AuthenticationError(AuthFailure.USER_INVALID)
    return AuthenticatedUser(user_id=record.user_id, is_platform_admin=record.is_platform_admin)


# ---------------------------------------------------------------- authorization


def require_platform_admin(
    user: Annotated[AuthenticatedUser, Depends(current_user)],
) -> AdminPrincipal:
    """Guard of every ``/api/v1/admin/*`` route: 401 if unauthenticated, 403 if not an admin."""
    if not user.is_platform_admin:
        raise PermissionDeniedError
    return AdminPrincipal(user_id=user.user_id)


def parse_tenant_id(raw: str) -> UUID:
    """Parse the path ``tenant_id`` strictly (canonical hyphenated UUID, any letter case).

    A malformed value is a 404, the same answer as an unknown tenant, so the request input is never
    echoed in an error body (FastAPI's default 422 would repeat it).
    """
    try:
        parsed = UUID(raw)
    except ValueError:
        raise TenantNotFoundError from None
    if str(parsed) != raw.lower():
        raise TenantNotFoundError
    return parsed


class TenantGuard:
    """Guard of a client route: authenticate, resolve the membership, check the permission.

    The tenant comes from the path (a selector only) and is confirmed by the membership directory;
    the returned principal carries the verified tenant. A platform admin has no special standing
    here: without a membership the answer is 404, like anyone else.
    """

    def __init__(self, permission: Permission) -> None:
        self.permission = permission

    def __call__(
        self,
        tenant_id: Annotated[str, PathParam()],
        user: Annotated[AuthenticatedUser, Depends(current_user)],
        memberships: Annotated[MembershipDirectory, Depends(get_membership_directory)],
        role_permissions: Annotated[
            Mapping[TenantRole, frozenset[Permission]], Depends(get_role_permissions)
        ],
    ) -> TenantPrincipal:
        wanted = parse_tenant_id(tenant_id)
        scope = memberships.resolve(user.user_id, wanted)
        if scope is None or scope.tenant_id != wanted:
            raise TenantNotFoundError
        if not is_permitted(scope.role, self.permission, role_permissions):
            raise PermissionDeniedError
        return TenantPrincipal(user_id=user.user_id, tenant=scope)


def require(permission: Permission) -> TenantGuard:
    """Build the guard a client route declares: ``Depends(require(Permission.TENANT_READ))``."""
    return TenantGuard(permission)
