"""Admin routes (AUTH-T3): non-admins get 403 on every admin route; forged claims have no effect."""

import pytest

from tests.rbac_support import (
    ADMIN_ID,
    OTHER_USER_ID,
    World,
    build_world,
    effective_routes,
    forged_claims_token,
)

TENANTS = "/api/v1/admin/tenants"
EXECUTION = "/api/v1/admin/execution"
PLANS = "/api/v1/admin/plans"
NON_ADMINS = ["owner_a", "member_a", "viewer_a", "outsider"]


@pytest.fixture
def world() -> World:
    return build_world()


def admin_paths(world: World) -> list[str]:
    paths = [
        route.path
        for route in effective_routes(world.app)
        if route.is_http
        and route.path.startswith("/api/v1/admin")
        and not route.path.startswith(
            (TENANTS, EXECUTION, PLANS)
        )  # POST only: tests/test_admin_tenants_api.py
    ]
    assert paths, "no admin routes were found, so this test would prove nothing"
    return paths


def test_platform_admin_reads_admin_routes(world: World) -> None:
    for path in admin_paths(world):
        response = world.get(path, world.tokens["admin"])
        assert response.status_code == 200
        assert response.json() == {"user_id": str(ADMIN_ID), "is_platform_admin": True}


@pytest.mark.parametrize("user", NON_ADMINS)
def test_non_admins_get_403_on_every_admin_route(world: World, user: str) -> None:
    for path in admin_paths(world):
        response = world.get(path, world.tokens[user])
        assert response.status_code == 403
        assert response.json() == {"detail": "Forbidden"}
        assert "www-authenticate" not in response.headers


def test_unauthenticated_requests_get_401_not_403_on_admin_routes(world: World) -> None:
    for path in admin_paths(world):
        assert world.client.get(path).status_code == 401


def test_admin_status_comes_from_the_user_record_only(world: World) -> None:
    """Same token, different stored flag: the answer follows the directory, nothing else."""
    token = world.tokens["outsider"]
    assert world.get("/api/v1/admin/me", token).status_code == 403
    world.users.add(OTHER_USER_ID, admin=True)
    assert world.get("/api/v1/admin/me", token).status_code == 200


def test_forged_user_metadata_admin_claim_has_no_effect(world: World) -> None:
    token = forged_claims_token()
    world.verifier.register(token, OTHER_USER_ID)  # a real, non-admin user
    for path in admin_paths(world):
        assert world.get(path, token).status_code == 403


def test_admin_flag_in_headers_or_query_has_no_effect(world: World) -> None:
    headers = {
        "Authorization": f"Bearer {world.tokens['member_a']}",
        "X-Is-Platform-Admin": "true",
        "X-User-Role": "admin",
    }
    response = world.client.get(
        "/api/v1/admin/me?is_platform_admin=true&role=admin", headers=headers
    )
    assert response.status_code == 403
