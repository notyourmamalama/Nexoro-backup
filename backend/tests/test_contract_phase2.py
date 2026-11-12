"""Tests of the frozen Phase 2 contract (docs/PHASE2_CONTRACT.md). Offline: no DB, no network."""

import ast
import hashlib
import inspect
import json
from dataclasses import fields
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from pydantic import BaseModel, ValidationError

from app.core.security.contracts import (
    ERROR_RESPONSES,
    AdminPrincipal,
    AuditEvent,
    AuditSink,
    AuthenticatedUser,
    AuthenticationError,
    AuthFailure,
    MembershipDirectory,
    Permission,
    PermissionDeniedError,
    TenantContextRequest,
    TenantNotFoundError,
    TenantPrincipal,
    TenantRole,
    TenantScope,
    TokenVerifier,
    UserDirectory,
    UserRecord,
    VerifiedToken,
)
from app.schemas.identity import AdminMeResponse, MembershipOut, MeResponse, TenantMeResponse

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
CONTRACT_DIR = ROOT / "contracts" / "phase2"
CONTRACTS_PY = BACKEND / "app" / "core" / "security" / "contracts.py"

USER = UUID("00000000-0000-4000-8000-000000000001")
TENANT = UUID("00000000-0000-4000-8000-0000000000a1")
NOW = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)


def _principal() -> TenantPrincipal:
    return TenantPrincipal(
        user_id=USER, tenant=TenantScope(tenant_id=TENANT, role=TenantRole.VIEWER)
    )


def _audit(metadata: dict[str, str | int | bool]) -> AuditEvent:
    return AuditEvent(
        action="member.removed",
        actor_type="user",
        actor_id=USER,
        tenant_id=TENANT,
        target_type="membership",
        target_id="x",
        request_id=None,
        ip=None,
        metadata=metadata,
    )


# ---------------------------------------------------------------- principals and context derivation


def test_tenant_principal_derives_a_tenant_context() -> None:
    context = _principal().context()
    assert context == TenantContextRequest(kind="tenant", tenant_id=TENANT, user_id=USER)


def test_admin_principal_derives_only_a_platform_context() -> None:
    context = AdminPrincipal(user_id=USER).platform_context()
    assert context == TenantContextRequest(kind="platform_admin", tenant_id=None, user_id=USER)


def test_admin_principal_has_no_way_to_act_on_one_tenant() -> None:
    """Acting on a tenant needs an audited support authorization that is not designed (DS-14)."""
    public = {name for name in dir(AdminPrincipal) if not name.startswith("_")}
    assert public == {"user_id", "platform_context"}
    assert not hasattr(AdminPrincipal, "for_tenant")


def test_principal_public_surfaces_are_exactly_as_frozen() -> None:
    assert {n for n in dir(TenantPrincipal) if not n.startswith("_")} == {
        "user_id",
        "tenant",
        "context",
    }
    assert {f.name for f in fields(AuthenticatedUser)} == {"user_id", "is_platform_admin"}
    assert {f.name for f in fields(TenantScope)} == {"tenant_id", "role"}
    assert {f.name for f in fields(UserRecord)} == {"user_id", "is_active", "is_platform_admin"}


@pytest.mark.parametrize(
    ("kind", "tenant_id", "valid"),
    [
        ("tenant", TENANT, True),
        ("tenant", None, False),
        ("admin_tenant", TENANT, True),
        ("admin_tenant", None, False),
        ("platform_admin", None, True),
        ("platform_admin", TENANT, False),
    ],
)
def test_tenant_context_request_invariants(kind: Any, tenant_id: UUID | None, valid: bool) -> None:
    if valid:
        TenantContextRequest(kind=kind, tenant_id=tenant_id, user_id=USER)
    else:
        with pytest.raises(ValueError):
            TenantContextRequest(kind=kind, tenant_id=tenant_id, user_id=USER)


def test_only_the_contract_module_constructs_tenant_context_requests() -> None:
    offenders: list[str] = []
    for path in sorted((BACKEND / "app").rglob("*.py")):
        if path == CONTRACTS_PY:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
                if name == "TenantContextRequest":
                    offenders.append(str(path.relative_to(BACKEND)))
    assert offenders == []


def _instances() -> list[Any]:
    scope = TenantScope(tenant_id=TENANT, role=TenantRole.OWNER)
    return [
        VerifiedToken(subject=USER, issuer="i", audience="a", issued_at=NOW, expires_at=NOW),
        UserRecord(user_id=USER, is_active=True, is_platform_admin=False),
        scope,
        AuthenticatedUser(user_id=USER, is_platform_admin=False),
        TenantPrincipal(user_id=USER, tenant=scope),
        AdminPrincipal(user_id=USER),
        TenantContextRequest(kind="tenant", tenant_id=TENANT, user_id=USER),
        _audit({"role": "owner"}),
    ]


@pytest.mark.parametrize("instance", _instances(), ids=lambda i: type(i).__name__)
def test_contract_types_are_immutable(instance: Any) -> None:
    first_field = fields(instance)[0].name
    with pytest.raises(AttributeError):
        setattr(instance, first_field, None)


# ---------------------------------------------------------------- permissions and roles


def test_permission_registry_has_exactly_the_phase2_permission() -> None:
    assert {p.value for p in Permission} == {"tenant.read"}


def test_roles_are_the_three_approved_roles() -> None:
    assert {r.value for r in TenantRole} == {"owner", "member", "viewer"}


# ------------------------------------------------ tokens carry no authorization data


def test_verified_token_has_no_authorization_fields() -> None:
    names = {f.name for f in fields(VerifiedToken)}
    assert names == {"subject", "issuer", "audience", "issued_at", "expires_at", "assurance_level"}
    forbidden = {
        "role",
        "roles",
        "email",
        "user_metadata",
        "app_metadata",
        "is_platform_admin",
        "tenant_id",
        "permissions",
    }
    assert not names & forbidden


def test_verified_token_requires_timezone_aware_timestamps() -> None:
    naive = datetime(2026, 11, 13, 12, 0)
    with pytest.raises(ValueError):
        VerifiedToken(subject=USER, issuer="i", audience="a", issued_at=naive, expires_at=NOW)
    with pytest.raises(ValueError):
        VerifiedToken(subject=USER, issuer="i", audience="a", issued_at=NOW, expires_at=naive)


# ---------------------------------------------------------------- errors


def test_error_responses_are_exactly_the_frozen_table() -> None:
    assert set(ERROR_RESPONSES) == {AuthenticationError, PermissionDeniedError, TenantNotFoundError}
    expected = {
        AuthenticationError: (401, "error_401.json", {"WWW-Authenticate": "Bearer"}),
        PermissionDeniedError: (403, "error_403.json", {}),
        TenantNotFoundError: (404, "error_404.json", {}),
    }
    for exception, (status, filename, headers) in expected.items():
        response = ERROR_RESPONSES[exception]
        body = json.loads((CONTRACT_DIR / filename).read_text(encoding="utf-8"))
        assert response.status_code == status
        assert {"detail": response.detail} == body
        assert dict(response.headers) == headers


def test_authentication_error_carries_a_category_and_no_token() -> None:
    error = AuthenticationError(AuthFailure.EXPIRED)
    assert error.category is AuthFailure.EXPIRED
    assert error.args == ("authentication failed",)
    assert str(error) == "authentication failed"


# ---------------------------------------------------------------- audit


@pytest.mark.parametrize(
    "key",
    [
        "token",
        "access_token",
        "Authorization",
        "api_key",
        "client_secret",
        "password",
        "cookie_value",
        "jwt_id",
        "hmac_sig",
        "private_key",
        "signature",
    ],
)
def test_audit_metadata_rejects_secret_like_keys(key: str) -> None:
    with pytest.raises(ValueError):
        _audit({key: "x"})


def test_audit_metadata_accepts_plain_summaries() -> None:
    assert _audit({"role": "owner", "count": 3, "dry_run": True}).metadata["count"] == 3


# ---------------------------------------------------------------- protocols and module hygiene


@pytest.mark.parametrize(
    ("protocol", "methods"),
    [
        (TokenVerifier, {"verify"}),
        (UserDirectory, {"get_active"}),
        (MembershipDirectory, {"resolve", "list_active"}),
        (AuditSink, {"record"}),
    ],
)
def test_protocols_are_exactly_as_frozen_and_synchronous(protocol: type, methods: set[str]) -> None:
    found = {
        name: member
        for name, member in inspect.getmembers(protocol, inspect.isfunction)
        if not name.startswith("_")
    }
    assert set(found) == methods
    assert not any(inspect.iscoroutinefunction(member) for member in found.values())


def test_contract_module_is_synchronous_and_independent_of_the_database() -> None:
    tree = ast.parse(CONTRACTS_PY.read_text(encoding="utf-8"))
    assert not any(isinstance(node, ast.AsyncFunctionDef) for node in ast.walk(tree))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
        elif isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
    assert imported <= {"collections", "dataclasses", "datetime", "enum", "types", "typing", "uuid"}


# ---------------------------------------------------------------- response schemas and examples


@pytest.mark.parametrize(
    ("model", "filename"),
    [
        (MeResponse, "me.json"),
        (TenantMeResponse, "tenant_me.json"),
        (AdminMeResponse, "admin_me.json"),
    ],
)
def test_schemas_round_trip_their_example_payloads(model: type[BaseModel], filename: str) -> None:
    data = json.loads((CONTRACT_DIR / filename).read_text(encoding="utf-8"))
    assert model.model_validate(data).model_dump(mode="json") == data


@pytest.mark.parametrize("model", [MeResponse, TenantMeResponse, AdminMeResponse, MembershipOut])
def test_schemas_forbid_unknown_fields(model: type[BaseModel]) -> None:
    filename = {
        MeResponse: "me.json",
        TenantMeResponse: "tenant_me.json",
        AdminMeResponse: "admin_me.json",
    }.get(model)
    if filename is None:
        data: dict[str, Any] = {"tenant_id": str(TENANT), "role": "owner"}
    else:
        data = json.loads((CONTRACT_DIR / filename).read_text(encoding="utf-8"))
    with pytest.raises(ValidationError):
        model.model_validate({**data, "email": "someone@example.invalid"})


def test_schemas_never_expose_sensitive_fields() -> None:
    names: set[str] = set()
    for model in (MeResponse, TenantMeResponse, AdminMeResponse, MembershipOut):
        names |= set(model.model_fields)
    assert not names & {
        "email",
        "display_name",
        "is_active",
        "token",
        "claims",
        "kid",
        "status",
        "tenant_name",
    }


def test_schemas_reject_unknown_roles_and_non_admin_admin_payloads() -> None:
    with pytest.raises(ValidationError):
        MembershipOut.model_validate({"tenant_id": str(TENANT), "role": "superadmin"})
    with pytest.raises(ValidationError):
        AdminMeResponse.model_validate({"user_id": str(USER), "is_platform_admin": False})


# ---------------------------------------------------------------- freeze marker


FROZEN_FILES = [
    "backend/app/core/security/contracts.py",
    "backend/app/schemas/identity.py",
    "contracts/phase2/admin_me.json",
    "contracts/phase2/error_401.json",
    "contracts/phase2/error_403.json",
    "contracts/phase2/error_404.json",
    "contracts/phase2/me.json",
    "contracts/phase2/tenant_me.json",
]


def test_freeze_manifest_matches_the_frozen_files() -> None:
    manifest = (CONTRACT_DIR / "FREEZE.sha256").read_text(encoding="utf-8").splitlines()
    recorded: dict[str, str] = {}
    for line in manifest:
        digest, _, path = line.partition(" *")
        recorded[path] = digest
    assert sorted(recorded) == sorted(FROZEN_FILES)
    for path, digest in recorded.items():
        content = (ROOT / path).read_bytes().replace(b"\r\n", b"\n")
        assert hashlib.sha256(content).hexdigest() == digest, path
