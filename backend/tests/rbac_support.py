"""In-memory test doubles for the RBAC and route-authorization tests. No database, no network.

The fakes follow the frozen Protocols in ``app.core.security.contracts`` and count every call, so
tests can prove the directories are asked on every request (no caching).
"""

import base64
import json
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import cast
from uuid import UUID

from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from httpx import Response

from app.api import deps
from app.core.config import Settings
from app.core.security.contracts import (
    AuditEvent,
    AuthenticationError,
    AuthFailure,
    Permission,
    TenantRole,
    TenantScope,
    UserRecord,
    VerifiedToken,
)
from app.main import create_app

# Ids match contracts/phase2/*.json so responses can be compared with the frozen examples.
USER_ID = UUID("00000000-0000-4000-8000-000000000001")
OTHER_USER_ID = UUID("00000000-0000-4000-8000-000000000002")
ADMIN_ID = UUID("00000000-0000-4000-8000-0000000000ff")
TENANT_A = UUID("00000000-0000-4000-8000-0000000000a1")
TENANT_B = UUID("00000000-0000-4000-8000-0000000000a2")
TENANT_C = UUID("00000000-0000-4000-8000-0000000000a3")
GHOST_ID = UUID("00000000-0000-4000-8000-0000000000ee")  # verified, but not in the user directory
MISSING_TENANT = UUID("00000000-0000-4000-8000-0000000000dd")

NOW = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)


class ExtraPermission(StrEnum):
    """Test-only second permission: the real registry has only ``tenant.read`` in Phase 2."""

    TENANT_WRITE = "tenant.write"


def extra_permission() -> Permission:
    """The test-only permission, typed as ``Permission`` (the guard only compares values)."""
    return cast(Permission, ExtraPermission.TENANT_WRITE)


def second_registry() -> Mapping[TenantRole, frozenset[Permission]]:
    """A second registry: owner and member may write, viewer may only read."""
    read = Permission.TENANT_READ
    write = extra_permission()
    return {
        TenantRole.OWNER: frozenset({read, write}),
        TenantRole.MEMBER: frozenset({read, write}),
        TenantRole.VIEWER: frozenset({read}),
    }


class FakeTokenVerifier:
    """Maps opaque token strings to subjects. Counts calls. Never reads claims."""

    def __init__(self) -> None:
        self.calls = 0
        self._subjects: dict[str, UUID] = {}
        self.seen_tokens: list[str] = []

    def issue(self, subject: UUID) -> str:
        token = f"tok-{len(self._subjects) + 1}-{subject.hex[:8]}"
        self._subjects[token] = subject
        return token

    def register(self, token: str, subject: UUID) -> None:
        """Vouch for a specific token string (for example one that carries forged claims)."""
        self._subjects[token] = subject

    def verify(self, token: str) -> VerifiedToken:
        self.calls += 1
        self.seen_tokens.append(token)
        subject = self._subjects.get(token)
        if subject is None:
            raise AuthenticationError(AuthFailure.SIGNATURE)
        return VerifiedToken(
            subject=subject,
            issuer="https://issuer.invalid",
            audience="nexoro",
            issued_at=NOW,
            expires_at=NOW + timedelta(hours=1),
            assurance_level="aal2",  # a complete sign-in; test_admin_second_step has the others
        )


class FakeUserDirectory:
    def __init__(self) -> None:
        self.calls = 0
        self.records: dict[UUID, UserRecord] = {}
        # Lets a test force a raw answer past the normal filtering (defence-in-depth checks).
        self.forced: dict[UUID, UserRecord] = {}

    def add(self, user_id: UUID, *, active: bool = True, admin: bool = False) -> None:
        self.records[user_id] = UserRecord(
            user_id=user_id, is_active=active, is_platform_admin=admin
        )

    def get_active(self, user_id: UUID) -> UserRecord | None:
        self.calls += 1
        if user_id in self.forced:
            return self.forced[user_id]
        record = self.records.get(user_id)
        if record is None or not record.is_active:
            return None
        return record


@dataclass
class _Membership:
    role: TenantRole
    active: bool = True


@dataclass
class FakeMembershipDirectory:
    """Filters like the contract says: inactive membership or suspended tenant resolves to None."""

    resolve_calls: int = 0
    list_calls: int = 0
    memberships: dict[tuple[UUID, UUID], _Membership] = field(default_factory=dict)
    suspended_tenants: set[UUID] = field(default_factory=set)
    existing_tenants: set[UUID] = field(default_factory=set)
    # Lets a test force a raw answer (for example a bogus role) past the normal filtering.
    forced: dict[tuple[UUID, UUID], TenantScope] = field(default_factory=dict)

    def add(self, user_id: UUID, tenant_id: UUID, role: TenantRole, *, active: bool = True) -> None:
        self.existing_tenants.add(tenant_id)
        self.memberships[(user_id, tenant_id)] = _Membership(role, active)

    def resolve(self, user_id: UUID, tenant_id: UUID) -> TenantScope | None:
        self.resolve_calls += 1
        forced = self.forced.get((user_id, tenant_id))
        if forced is not None:
            return forced
        membership = self.memberships.get((user_id, tenant_id))
        if membership is None or not membership.active or tenant_id in self.suspended_tenants:
            return None
        return TenantScope(tenant_id=tenant_id, role=membership.role)

    def list_active(self, user_id: UUID) -> list[TenantScope]:
        self.list_calls += 1
        return [
            TenantScope(tenant_id=tenant_id, role=m.role)
            for (uid, tenant_id), m in self.memberships.items()
            if uid == user_id and m.active and tenant_id not in self.suspended_tenants
        ]


class FakeAuditSink:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def record(self, event: AuditEvent) -> None:
        self.events.append(event)


@dataclass
class World:
    """An app wired to in-memory fakes, plus the fakes and ready-made tokens."""

    app: FastAPI
    client: TestClient
    verifier: FakeTokenVerifier
    users: FakeUserDirectory
    memberships: FakeMembershipDirectory
    audit: FakeAuditSink
    tokens: dict[str, str]

    def get(self, path: str, token: str | None = None) -> Response:
        headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
        response: Response = self.client.get(path, headers=headers)
        return response


def build_world(*, registry: Mapping[TenantRole, frozenset[Permission]] | None = None) -> World:
    """A fully wired app. Users: ``owner_a`` (owner of A, viewer of B), ``member_a``, ``viewer_a``,
    ``outsider`` (no memberships), ``admin`` (platform admin, no memberships), ``inactive``."""
    app = create_app(Settings(_env_file=None, environment="test"), uploads_allowed=True)
    verifier = FakeTokenVerifier()
    users = FakeUserDirectory()
    memberships = FakeMembershipDirectory()
    audit = FakeAuditSink()

    ids = {
        "owner_a": USER_ID,
        "member_a": UUID("00000000-0000-4000-8000-000000000011"),
        "viewer_a": UUID("00000000-0000-4000-8000-000000000012"),
        "outsider": OTHER_USER_ID,
        "inactive": UUID("00000000-0000-4000-8000-000000000013"),
        "admin": ADMIN_ID,
    }
    for name, user_id in ids.items():
        users.add(user_id, active=name != "inactive", admin=name == "admin")
    memberships.existing_tenants.update({TENANT_A, TENANT_B, TENANT_C})
    memberships.add(ids["owner_a"], TENANT_A, TenantRole.OWNER)
    memberships.add(ids["owner_a"], TENANT_B, TenantRole.VIEWER)
    memberships.add(ids["member_a"], TENANT_A, TenantRole.MEMBER)
    memberships.add(ids["viewer_a"], TENANT_A, TenantRole.VIEWER)
    memberships.add(ids["inactive"], TENANT_A, TenantRole.OWNER)
    # The outsider belongs only to tenant C, so tenants A and B are "someone else's".
    memberships.add(ids["outsider"], TENANT_C, TenantRole.OWNER)

    app.dependency_overrides[deps.get_token_verifier] = lambda: verifier
    app.dependency_overrides[deps.get_user_directory] = lambda: users
    app.dependency_overrides[deps.get_membership_directory] = lambda: memberships
    app.dependency_overrides[deps.get_audit_sink] = lambda: audit
    if registry is not None:
        app.dependency_overrides[deps.get_role_permissions] = lambda: registry

    tokens = {name: verifier.issue(user_id) for name, user_id in ids.items()}
    return World(app, TestClient(app), verifier, users, memberships, audit, tokens)


def forged_claims_token() -> str:
    """A JWT-shaped string whose payload claims admin rights in every place a claim could sit."""

    def part(data: dict[str, object]) -> str:
        raw = json.dumps(data).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    header = part({"alg": "none", "typ": "JWT"})
    payload = part(
        {
            "sub": str(OTHER_USER_ID),
            "role": "admin",
            "is_platform_admin": True,
            "user_metadata": {"is_platform_admin": True, "role": "owner"},
            "app_metadata": {"role": "service_role", "is_platform_admin": True},
        }
    )
    return f"{header}.{payload}."


@dataclass(frozen=True)
class RouteInfo:
    """One effective route of an app: its full path and, for plain HTTP routes, its dependants."""

    path: str
    is_http: bool  # False for websockets, mounts and anything that is not a plain HTTP API route
    dependant: Dependant | None


def _flatten(routes: Iterable[object]) -> Iterator[RouteInfo]:
    """Walk an app's routes. Newer FastAPI keeps included routers lazy (``_IncludedRouter``) and
    exposes each final route as an "effective" context; older versions list the routes directly.
    Both shapes are handled by duck typing so the check does not depend on one FastAPI release."""
    for route in routes:
        if hasattr(route, "effective_candidates"):  # a lazily included router
            yield from _flatten(route.effective_candidates())
            continue
        inner = getattr(route, "starlette_route", None)
        path = getattr(route, "path", "") or getattr(inner, "path", "") or ""
        is_http = isinstance(getattr(route, "original_route", route), APIRoute)
        dependant = getattr(route, "dependant", None) if is_http else None
        yield RouteInfo(path=path, is_http=is_http, dependant=dependant)


def effective_routes(app: FastAPI) -> list[RouteInfo]:
    return list(_flatten(app.routes))
