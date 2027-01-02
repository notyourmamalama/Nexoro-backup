"""Authentication and authorization dependencies (plain synchronous ``def``).

Order of checks, always the same: authenticate (401), then for a platform admin account the second
sign-in step (403 ``mfa_required``), then for client routes resolve the
membership (404), then check the permission (403). Nothing about authorization comes from a token
claim, a header other than ``Authorization``, a query value or a request body. The directories are
asked on EVERY request and nothing is cached, so removal or suspension applies on the next request.

The provider functions below fail closed: an app with no configured directories denies everything.
Tests (and, at integration, the real wiring) replace them through ``app.dependency_overrides``.
"""

from collections.abc import Mapping
from functools import lru_cache
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request, Response
from fastapi import Path as PathParam

from app.core.config import get_settings
from app.core.security.authentication import (
    SecondStepRequiredError,
    authenticate,
    bearer_token_from_header,
)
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
from app.core.security.signature import build_token_verifier
from app.policy import ROLE_PERMISSIONS, is_permitted

# ---------------------------------------------------------------- fail-closed default providers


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


@lru_cache(maxsize=1)
def _configured_token_verifier() -> TokenVerifier | None:
    """Built once per process, so the signing-key cache is shared by every request."""
    return build_token_verifier(get_settings())


def get_token_verifier() -> TokenVerifier:
    """The real verifier when the issuer AND the signing algorithms are configured, else the
    fail-closed one. No algorithm is assumed: with ``AUTH_JWT_ALGORITHMS`` unset, nothing
    verifies."""
    return _configured_token_verifier() or _UnconfiguredTokenVerifier()


def get_user_directory(request: Request) -> UserDirectory:
    """The directories ``create_app(directories=...)`` installed, else the fail-closed one.

    There is no other source and no fallback to a fake: with nothing installed, no user exists."""
    installed = getattr(request.app.state, "directories", None)
    return installed.users if installed is not None else _UnconfiguredUserDirectory()


def get_membership_directory(request: Request) -> MembershipDirectory:
    installed = getattr(request.app.state, "directories", None)
    return installed.memberships if installed is not None else _UnconfiguredMembershipDirectory()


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
    if len(values) != 1:  # several Authorization headers are never accepted, even identical ones
        raise AuthenticationError(AuthFailure.MALFORMED)
    return bearer_token_from_header(values[0])  # the one canonical header parser


def current_user(
    token: Annotated[str, Depends(bearer_token)],
    verifier: Annotated[TokenVerifier, Depends(get_token_verifier)],
    users: Annotated[UserDirectory, Depends(get_user_directory)],
) -> AuthenticatedUser:
    """An authenticated, active user. Admin status comes from the stored user record only.

    Delegates to the one canonical authentication step (``authenticate``): the token is verified,
    then the user is asked of the directory on every request. Nothing is duplicated here.
    """
    return authenticate(token, verifier, users)


SECOND_STEP_PASSED = "aal2"  # Supabase's mark on a token


def require_second_step(
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    token: Annotated[str, Depends(bearer_token)],
    verifier: Annotated[TokenVerifier, Depends(get_token_verifier)],
) -> AuthenticatedUser:
    """A platform admin account must have passed the second sign-in step, on every guarded route
    (``TenantGuard`` asks the same of a workspace's owner).

    Who is an admin comes from the user record; the verified token only says how they signed in.
    ``/api/v1/me`` does not use this, so the sign-in page can learn that it must ask for the code.
    """
    if user.is_platform_admin and verifier.verify(token).assurance_level != SECOND_STEP_PASSED:
        raise SecondStepRequiredError
    return user


# ---------------------------------------------------------------- authorization


def require_platform_admin(
    user: Annotated[AuthenticatedUser, Depends(require_second_step)],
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
    here: without a membership the answer is 404, like anyone else (after the second step).
    An owner must have passed the second sign-in step; a member or viewer need not (S10-T03).
    """

    def __init__(self, permission: Permission) -> None:
        self.permission = permission

    def __call__(
        self,
        tenant_id: Annotated[str, PathParam()],
        user: Annotated[AuthenticatedUser, Depends(require_second_step)],
        token: Annotated[str, Depends(bearer_token)],
        verifier: Annotated[TokenVerifier, Depends(get_token_verifier)],
        memberships: Annotated[MembershipDirectory, Depends(get_membership_directory)],
        role_permissions: Annotated[
            Mapping[TenantRole, frozenset[Permission]], Depends(get_role_permissions)
        ],
    ) -> TenantPrincipal:
        wanted = parse_tenant_id(tenant_id)
        scope = memberships.resolve(user.user_id, wanted)
        if scope is None or scope.tenant_id != wanted:
            raise TenantNotFoundError
        if (
            scope.role is TenantRole.OWNER
            and verifier.verify(token).assurance_level != SECOND_STEP_PASSED
        ):
            raise SecondStepRequiredError
        if not is_permitted(scope.role, self.permission, role_permissions):
            raise PermissionDeniedError
        return TenantPrincipal(user_id=user.user_id, tenant=scope)


def require(permission: Permission) -> TenantGuard:
    """Build the guard a client route declares: ``Depends(require(Permission.TENANT_READ))``."""
    return TenantGuard(permission)


def require_uploads(
    request: Request, _: Annotated[TenantPrincipal, Depends(require(Permission.TENANT_READ))]
) -> None:
    """Guard of every route that accepts a client's file: off unless switched on."""
    if not getattr(request.app.state, "uploads_allowed", False):
        raise HTTPException(status_code=403, detail="uploads_off")
