"""Client routes: membership (404), permission (403), role matrix, no caching, tenant selector."""

from collections.abc import Callable
from typing import cast
from uuid import UUID

import pytest
from fastapi import APIRouter, Depends
from httpx import Response

from app.api import deps
from app.core.security.contracts import Permission, TenantPrincipal, TenantRole, TenantScope
from tests.rbac_support import (
    ADMIN_ID,
    MISSING_TENANT,
    OTHER_USER_ID,
    TENANT_A,
    TENANT_B,
    TENANT_C,
    USER_ID,
    World,
    build_world,
    extra_permission,
    second_registry,
)


def client_path(tenant: UUID | str) -> str:
    return f"/api/v1/client/tenants/{tenant}/me"


@pytest.fixture
def world() -> World:
    return build_world()


def fingerprint(response: Response) -> tuple[int, bytes, tuple[tuple[str, str], ...]]:
    """Everything a client can observe, for byte-for-byte comparisons."""
    headers = tuple(sorted((k, v) for k, v in response.headers.items() if k != "date"))
    return response.status_code, response.content, headers


# ----------------------------------------------------------------------- happy paths


@pytest.mark.parametrize(
    ("user", "tenant", "role"),
    [
        ("owner_a", TENANT_A, "owner"),
        ("owner_a", TENANT_B, "viewer"),
        ("member_a", TENANT_A, "member"),
        ("viewer_a", TENANT_A, "viewer"),
    ],
)
def test_every_role_reads_its_own_tenant(world: World, user: str, tenant: UUID, role: str) -> None:
    response = world.get(client_path(tenant), world.tokens[user])
    assert response.status_code == 200
    assert response.json()["role"] == role
    assert response.json()["tenant_id"] == str(tenant)


def test_tenant_path_is_case_insensitive_uuid(world: World) -> None:
    response = world.get(client_path(str(TENANT_A).upper()), world.tokens["owner_a"])
    assert response.status_code == 200
    assert response.json()["tenant_id"] == str(TENANT_A)


# ----------------------------------------------------------------------- 404: indistinguishable


def test_non_member_inactive_membership_suspended_and_nonexistent_tenant_are_identical(
    world: World,
) -> None:
    # 1. non-member: the outsider asks for tenant A
    non_member = world.get(client_path(TENANT_A), world.tokens["outsider"])
    # 2. inactive membership: the "inactive" user is deactivated as a user, so use a fresh user
    #    whose membership (not account) is inactive

    world.memberships.add(OTHER_USER_ID, TENANT_B, TenantRole.OWNER, active=False)
    inactive_membership = world.get(client_path(TENANT_B), world.tokens["outsider"])
    # 3. suspended tenant: the owner of A asks after A is suspended
    world.memberships.suspended_tenants.add(TENANT_A)
    suspended = world.get(client_path(TENANT_A), world.tokens["owner_a"])
    # 4. nonexistent tenant
    nonexistent = world.get(client_path(MISSING_TENANT), world.tokens["owner_a"])

    answers = {fingerprint(r) for r in (non_member, inactive_membership, suspended, nonexistent)}
    assert len(answers) == 1
    status, body, _ = answers.pop()
    assert status == 404
    assert body == b'{"detail":"Not Found"}'


def test_platform_admin_without_membership_gets_404_on_client_routes(world: World) -> None:
    for tenant in (TENANT_A, TENANT_B, TENANT_C, MISSING_TENANT):
        response = world.get(client_path(tenant), world.tokens["admin"])
        assert response.status_code == 404
        assert response.json() == {"detail": "Not Found"}


def test_platform_admin_with_a_membership_acts_as_that_role_only(world: World) -> None:

    world.memberships.add(ADMIN_ID, TENANT_A, TenantRole.VIEWER)
    response = world.get(client_path(TENANT_A), world.tokens["admin"])
    assert response.status_code == 200
    assert response.json()["role"] == "viewer"
    assert world.get(client_path(TENANT_B), world.tokens["admin"]).status_code == 404


def test_a_membership_answer_for_a_different_tenant_is_refused(world: World) -> None:
    """Defence in depth: the directory must answer for the tenant that was asked about."""

    world.memberships.forced[(USER_ID, TENANT_C)] = TenantScope(TENANT_A, TenantRole.OWNER)
    response = world.get(client_path(TENANT_C), world.tokens["owner_a"])
    assert response.status_code == 404


def test_the_returned_tenant_comes_from_the_verified_membership_not_the_path(
    world: World,
) -> None:
    response = world.get(client_path(TENANT_B), world.tokens["owner_a"])
    assert response.json() == {
        "user_id": response.json()["user_id"],
        "tenant_id": str(TENANT_B),
        "role": "viewer",
    }


def test_request_body_tenant_id_is_ignored(world: World) -> None:
    token = world.tokens["outsider"]  # a member of C only
    headers = {"Authorization": f"Bearer {token}"}
    body = {"tenant_id": str(TENANT_C), "role": "owner"}
    # Asking about A with a body that names C (the outsider's own tenant) must still be 404.
    response = world.client.request("GET", client_path(TENANT_A), headers=headers, json=body)
    assert response.status_code == 404
    # Asking about C works, and a body naming A changes nothing about the answer.
    own = world.client.request(
        "GET", client_path(TENANT_C), headers=headers, json={"tenant_id": str(TENANT_A)}
    )
    assert own.status_code == 200
    assert own.json()["tenant_id"] == str(TENANT_C)
    assert world.memberships.resolve_calls == 2
    assert world.memberships.list_calls == 0


# ----------------------------------------------------------------------- malformed tenant_id


@pytest.mark.parametrize(
    "raw",
    [
        "not-a-uuid",
        "123",
        "00000000000040008000000000a1",
        "00000000000040008000000000000a1a",  # 32 hex digits without hyphens
        "{00000000-0000-4000-8000-0000000000a1}",
        "urn:uuid:00000000-0000-4000-8000-0000000000a1",
        "00000000-0000-4000-8000-0000000000a1 ",
        "%3Cscript%3Ealert(1)%3C%2Fscript%3E",
        "a" * 500,
    ],
)
def test_malformed_tenant_id_is_a_plain_404_and_never_echoed(world: World, raw: str) -> None:
    response = world.client.get(
        f"/api/v1/client/tenants/{raw}/me",
        headers={"Authorization": f"Bearer {world.tokens['owner_a']}"},
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}
    assert raw not in response.text
    assert world.memberships.resolve_calls == 0  # rejected before asking the directory


def test_malformed_tenant_id_is_still_401_when_unauthenticated(world: World) -> None:
    response = world.client.get("/api/v1/client/tenants/not-a-uuid/me")
    assert response.status_code == 401
    assert "not-a-uuid" not in response.text


def test_malformed_and_unknown_tenant_ids_are_indistinguishable(world: World) -> None:
    token = world.tokens["owner_a"]
    malformed = world.get("/api/v1/client/tenants/not-a-uuid/me", token)
    unknown = world.get(client_path(MISSING_TENANT), token)
    assert fingerprint(malformed) == fingerprint(unknown)


# ----------------------------------------------------------------------- 403: the role matrix


def _write_app_world() -> World:
    """An app with a test-only route that needs a second permission, and a second role table."""
    world = build_world(registry=second_registry())
    router = APIRouter(prefix="/api/v1/client/tenants/{tenant_id}")

    @router.get("/write-check")
    def write_check(
        principal: TenantPrincipal = Depends(deps.require(extra_permission())),  # noqa: B008
    ) -> dict[str, str]:
        return {"role": principal.tenant.role.value}

    world.app.include_router(router)
    return world


WRITE_PATH: Callable[[UUID], str] = lambda tenant: f"/api/v1/client/tenants/{tenant}/write-check"  # noqa: E731


@pytest.mark.parametrize(
    ("user", "status"),
    [("owner_a", 200), ("member_a", 200), ("viewer_a", 403)],
)
def test_role_matrix_with_a_second_permission(user: str, status: int) -> None:
    world = _write_app_world()
    response = world.get(WRITE_PATH(TENANT_A), world.tokens[user])
    assert response.status_code == status
    if status == 403:
        assert response.json() == {"detail": "Forbidden"}


def test_every_role_still_reads_under_the_second_registry() -> None:
    world = _write_app_world()
    for user in ("owner_a", "member_a", "viewer_a"):
        assert world.get(client_path(TENANT_A), world.tokens[user]).status_code == 200


def test_owner_is_limited_to_their_own_tenants() -> None:
    world = _write_app_world()
    assert world.get(WRITE_PATH(TENANT_A), world.tokens["owner_a"]).status_code == 200
    # owner_a is only a viewer in B, and not a member at all of C
    assert world.get(WRITE_PATH(TENANT_B), world.tokens["owner_a"]).status_code == 403
    assert world.get(WRITE_PATH(TENANT_C), world.tokens["owner_a"]).status_code == 404


def test_the_real_registry_does_not_grant_the_second_permission() -> None:
    world = build_world()  # the real ROLE_PERMISSIONS
    router = APIRouter(prefix="/api/v1/client/tenants/{tenant_id}")

    @router.get("/write-check")
    def write_check(
        principal: TenantPrincipal = Depends(deps.require(extra_permission())),  # noqa: B008
    ) -> dict[str, str]:
        return {"role": principal.tenant.role.value}

    world.app.include_router(router)
    for user in ("owner_a", "member_a", "viewer_a"):
        assert world.get(WRITE_PATH(TENANT_A), world.tokens[user]).status_code == 403


def test_unknown_role_from_the_directory_is_denied(world: World) -> None:

    bogus = TenantScope(TENANT_A, cast(TenantRole, "superadmin"))
    world.memberships.forced[(USER_ID, TENANT_A)] = bogus
    response = world.get(client_path(TENANT_A), world.tokens["owner_a"])
    assert response.status_code == 403
    assert response.json() == {"detail": "Forbidden"}


def test_role_absent_from_the_registry_is_denied() -> None:
    registry = {TenantRole.OWNER: frozenset({Permission.TENANT_READ})}
    world = build_world(registry=registry)
    assert world.get(client_path(TENANT_A), world.tokens["owner_a"]).status_code == 200
    assert world.get(client_path(TENANT_A), world.tokens["member_a"]).status_code == 403
    assert world.get(client_path(TENANT_A), world.tokens["viewer_a"]).status_code == 403


# ----------------------------------------------------------------------- no caching


def test_directories_are_asked_on_every_request(world: World) -> None:
    token = world.tokens["owner_a"]
    for expected in (1, 2, 3):
        assert world.get(client_path(TENANT_A), token).status_code == 200
        assert world.memberships.resolve_calls == expected
        assert world.users.calls == expected
        assert world.verifier.calls == 2 * expected  # who it is, then an owner's second step


def test_me_asks_the_directories_on_every_request(world: World) -> None:
    token = world.tokens["owner_a"]
    for expected in (1, 2, 3):
        world.get("/api/v1/me", token)
        assert world.memberships.list_calls == expected
        assert world.users.calls == expected


def test_removal_applies_on_the_very_next_request(world: World) -> None:

    token = world.tokens["owner_a"]
    assert world.get(client_path(TENANT_A), token).status_code == 200
    del world.memberships.memberships[(USER_ID, TENANT_A)]
    assert world.get(client_path(TENANT_A), token).status_code == 404


def test_membership_deactivation_applies_on_the_very_next_request(world: World) -> None:

    token = world.tokens["owner_a"]
    assert world.get(client_path(TENANT_A), token).status_code == 200
    world.memberships.memberships[(USER_ID, TENANT_A)].active = False
    assert world.get(client_path(TENANT_A), token).status_code == 404


def test_tenant_suspension_applies_on_the_very_next_request(world: World) -> None:
    token = world.tokens["owner_a"]
    assert world.get(client_path(TENANT_A), token).status_code == 200
    world.memberships.suspended_tenants.add(TENANT_A)
    assert world.get(client_path(TENANT_A), token).status_code == 404
    world.memberships.suspended_tenants.discard(TENANT_A)
    assert world.get(client_path(TENANT_A), token).status_code == 200


def test_role_change_applies_on_the_very_next_request(world: World) -> None:

    token = world.tokens["owner_a"]
    assert world.get(client_path(TENANT_A), token).json()["role"] == "owner"
    world.memberships.memberships[(USER_ID, TENANT_A)].role = TenantRole.VIEWER
    assert world.get(client_path(TENANT_A), token).json()["role"] == "viewer"


def test_user_deactivation_applies_on_the_very_next_request(world: World) -> None:

    token = world.tokens["owner_a"]
    assert world.get(client_path(TENANT_A), token).status_code == 200
    world.users.add(USER_ID, active=False)
    assert world.get(client_path(TENANT_A), token).status_code == 401
    assert world.get("/api/v1/me", token).status_code == 401


def test_loss_of_admin_status_applies_on_the_very_next_request(world: World) -> None:

    token = world.tokens["admin"]
    assert world.get("/api/v1/admin/me", token).status_code == 200
    world.users.add(ADMIN_ID, admin=False)
    assert world.get("/api/v1/admin/me", token).status_code == 403
    world.users.add(ADMIN_ID, active=False, admin=True)
    assert world.get("/api/v1/admin/me", token).status_code == 401
