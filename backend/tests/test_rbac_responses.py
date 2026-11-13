"""Responses: frozen models, examples, error bodies and headers; no-store; own data only."""

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response

from app.core.config import Settings
from app.core.security.contracts import ERROR_RESPONSES
from app.main import create_app
from app.schemas.identity import AdminMeResponse, MeResponse, TenantMeResponse
from tests.rbac_support import TENANT_A, TENANT_C, USER_ID, World, build_world

CONTRACT_DIR = Path(__file__).resolve().parents[2] / "contracts" / "phase2"


def example(name: str) -> Any:
    return json.loads((CONTRACT_DIR / name).read_text(encoding="utf-8"))


@pytest.fixture
def world() -> World:
    return build_world()


# ------------------------------------------------------------------ success bodies


def test_me_matches_the_frozen_example_and_model(world: World) -> None:
    response = world.get("/api/v1/me", world.tokens["owner_a"])
    assert response.status_code == 200
    assert response.json() == example("me.json")
    assert MeResponse.model_validate(response.json()).user_id == USER_ID


def test_tenant_me_matches_the_frozen_example_and_model(world: World) -> None:
    response = world.get(f"/api/v1/client/tenants/{TENANT_A}/me", world.tokens["owner_a"])
    assert response.status_code == 200
    assert response.json() == example("tenant_me.json")
    TenantMeResponse.model_validate(response.json())


def test_admin_me_matches_the_frozen_example_and_model(world: World) -> None:
    response = world.get("/api/v1/admin/me", world.tokens["admin"])
    assert response.status_code == 200
    assert response.json() == example("admin_me.json")
    AdminMeResponse.model_validate(response.json())


def test_me_returns_only_the_callers_own_memberships(world: World) -> None:
    expected = {
        "owner_a": {str(TENANT_A): "owner", "00000000-0000-4000-8000-0000000000a2": "viewer"},
        "member_a": {str(TENANT_A): "member"},
        "viewer_a": {str(TENANT_A): "viewer"},
        "outsider": {str(TENANT_C): "owner"},
        "admin": {},
    }
    for user, memberships in expected.items():
        body = MeResponse.model_validate(world.get("/api/v1/me", world.tokens[user]).json())
        assert {str(m.tenant_id): m.role.value for m in body.memberships} == memberships


def test_me_omits_inactive_memberships_and_suspended_tenants(world: World) -> None:
    world.memberships.suspended_tenants.add(TENANT_A)
    body = MeResponse.model_validate(world.get("/api/v1/me", world.tokens["owner_a"]).json())
    assert {str(m.tenant_id) for m in body.memberships} == {"00000000-0000-4000-8000-0000000000a2"}


def test_responses_never_carry_sensitive_fields(world: World) -> None:
    forbidden = {"email", "display_name", "is_active", "token", "claims", "kid", "status"}
    for path, user in [
        ("/api/v1/me", "owner_a"),
        (f"/api/v1/client/tenants/{TENANT_A}/me", "owner_a"),
        ("/api/v1/admin/me", "admin"),
    ]:
        response = world.get(path, world.tokens[user])
        assert not forbidden & set(response.json())
        assert world.tokens[user] not in response.text


# ------------------------------------------------------------------ cache headers


def test_successful_responses_are_not_cacheable(world: World) -> None:
    for path, user in [
        ("/api/v1/me", "owner_a"),
        (f"/api/v1/client/tenants/{TENANT_A}/me", "owner_a"),
        ("/api/v1/admin/me", "admin"),
    ]:
        assert world.get(path, world.tokens[user]).headers["cache-control"] == "no-store"


# ------------------------------------------------------------------ frozen error bodies


def error_cases(world: World) -> list[tuple[int, Response]]:
    tenant_path = f"/api/v1/client/tenants/{TENANT_A}/me"
    return [
        (401, world.client.get("/api/v1/me")),
        (401, world.client.get(tenant_path)),
        (401, world.client.get("/api/v1/admin/me")),
        (401, world.get("/api/v1/me", "unknown-token")),
        (403, world.get("/api/v1/admin/me", world.tokens["member_a"])),
        (404, world.get(tenant_path, world.tokens["outsider"])),
        (404, world.get(tenant_path, world.tokens["admin"])),
    ]


@pytest.mark.parametrize("index", range(7))
def test_error_status_body_and_headers_equal_the_frozen_table(world: World, index: int) -> None:
    status, response = error_cases(world)[index]
    frozen = next(r for r in ERROR_RESPONSES.values() if r.status_code == status)
    assert response.status_code == status
    assert response.json() == example(f"error_{status}.json") == {"detail": frozen.detail}
    for name, value in frozen.headers.items():
        assert response.headers[name] == value
    # Headers beyond the frozen ones: cache directive, transport headers, CORS Vary.
    extra = set(response.headers) - {n.lower() for n in frozen.headers}
    assert extra == {"cache-control", "content-length", "content-type", "vary"}
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"] == "application/json"


def test_www_authenticate_only_on_401(world: World) -> None:
    for status, response in error_cases(world):
        assert ("www-authenticate" in response.headers) == (status == 401)


def test_error_bodies_are_identical_across_routes_for_the_same_status(world: World) -> None:
    by_status: dict[int, set[bytes]] = {}
    for status, response in error_cases(world):
        by_status.setdefault(status, set()).add(response.content)
    assert all(len(bodies) == 1 for bodies in by_status.values())


# ------------------------------------------------------------------ public and docs routes


def test_health_is_public_and_untouched_by_the_guards(world: World) -> None:
    response = world.client.get("/health")
    assert response.status_code == 200
    assert "cache-control" not in response.headers or response.headers["cache-control"] != ""


def test_docs_stay_available_outside_production_and_off_in_production() -> None:
    development = TestClient(create_app(Settings(_env_file=None, environment="development")))
    assert development.get("/docs").status_code == 200
    paths = development.get("/openapi.json").json()["paths"]
    assert {"/api/v1/me", "/api/v1/client/tenants/{tenant_id}/me", "/api/v1/admin/me"} <= set(paths)

    production: FastAPI = create_app(
        Settings(
            _env_file=None, environment="production", cors_origins=["https://app.nexoro.example"]
        )
    )
    prod_client = TestClient(production)
    assert prod_client.get("/docs").status_code == 404
    assert prod_client.get("/openapi.json").status_code == 404
    assert prod_client.get("/api/v1/me").status_code == 401
    assert prod_client.get("/health").status_code == 200


def test_production_does_not_echo_a_malformed_tenant_id() -> None:
    world = build_world()
    production = create_app(
        Settings(
            _env_file=None, environment="production", cors_origins=["https://app.nexoro.example"]
        )
    )
    production.dependency_overrides.update(world.app.dependency_overrides)
    client = TestClient(production)
    response = client.get(
        "/api/v1/client/tenants/<script>x</script>/me",
        headers={"Authorization": f"Bearer {world.tokens['owner_a']}"},
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}
    assert "script" not in response.text
