"""Agent management (offline): CRUD, authorization and tenant isolation against in-memory fakes."""

from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import Response

from app.agents.repository import InMemoryAgentRepository
from app.api.client.agents import get_agent_repository
from app.core.security.contracts import TenantRole
from tests.rbac_support import MISSING_TENANT, TENANT_A, TENANT_B, World, build_world

MEMBER_A = UUID("00000000-0000-4000-8000-000000000011")  # member_a in tests.rbac_support
BODY = {"name": "Support", "description": "Answers tickets", "instructions": "Be brief."}


def path(tenant: UUID | str, agent: UUID | str | None = None) -> str:
    base = f"/api/v1/client/tenants/{tenant}/agents"
    return base if agent is None else f"{base}/{agent}"


@pytest.fixture
def world() -> World:
    w = build_world()
    repository = InMemoryAgentRepository()
    w.app.dependency_overrides[get_agent_repository] = lambda: repository
    # member_a also belongs to tenant B (as a member), so a manager of B exists for isolation tests.
    w.memberships.add(MEMBER_A, TENANT_B, TenantRole.MEMBER)
    return w


def send(w: World, method: str, url: str, user: str | None, body: object = None) -> Response:
    headers = {"Authorization": f"Bearer {w.tokens[user]}"} if user else {}
    response: Response = w.client.request(method, url, headers=headers, json=body)
    return response


def make(w: World, user: str = "owner_a", tenant: UUID = TENANT_A) -> dict[str, Any]:
    response = send(w, "POST", path(tenant), user, BODY)
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()
    return created


# ------------------------------------------------------------------------------------------ CRUD


def test_create_read_list_update(world: World) -> None:
    created = make(world)
    assert created["enabled"] is True and "tenant_id" not in created
    agent_id = created["id"]
    assert send(world, "GET", path(TENANT_A, agent_id), "viewer_a").json() == created
    assert [a["id"] for a in send(world, "GET", path(TENANT_A), "viewer_a").json()] == [agent_id]

    patched = send(world, "PATCH", path(TENANT_A, agent_id), "member_a", {"enabled": False})
    assert patched.status_code == 200
    assert patched.json()["enabled"] is False and patched.json()["name"] == "Support"
    patched = send(world, "PATCH", path(TENANT_A, agent_id), "owner_a", {"description": ""})
    assert patched.json()["description"] == "" and patched.json()["enabled"] is False


def test_the_list_is_empty_for_a_new_tenant_and_responses_are_not_cached(world: World) -> None:
    response = send(world, "GET", path(TENANT_A), "owner_a")
    assert response.status_code == 200 and response.json() == []
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "body",
    [
        {**BODY, "name": "  "},
        {**BODY, "name": "x" * 101},
        {**BODY, "instructions": ""},
        {**BODY, "tenant_id": str(TENANT_B)},  # a body can never choose the tenant
        {**BODY, "id": str(uuid4())},
        {"name": "no instructions"},
    ],
)
def test_invalid_bodies_are_refused_and_nothing_is_stored(world: World, body: object) -> None:
    assert send(world, "POST", path(TENANT_A), "owner_a", body).status_code == 422
    assert send(world, "GET", path(TENANT_A), "owner_a").json() == []


def test_an_update_cannot_change_the_tenant_or_id(world: World) -> None:
    agent_id = make(world)["id"]
    for body in ({"tenant_id": str(TENANT_B)}, {"id": str(uuid4())}):
        assert send(world, "PATCH", path(TENANT_A, agent_id), "owner_a", body).status_code == 422


# ---------------------------------------------------------------------------------- authorization


def test_every_route_requires_authentication(world: World) -> None:
    agent_id = make(world)["id"]
    for method, url, body in (
        ("POST", path(TENANT_A), BODY),
        ("GET", path(TENANT_A), None),
        ("GET", path(TENANT_A, agent_id), None),
        ("PATCH", path(TENANT_A, agent_id), {"enabled": False}),
    ):
        assert send(world, method, url, None, body).status_code == 401


def test_a_viewer_reads_but_cannot_write(world: World) -> None:
    agent_id = make(world)["id"]
    assert send(world, "GET", path(TENANT_A), "viewer_a").status_code == 200
    assert send(world, "POST", path(TENANT_A), "viewer_a", BODY).status_code == 403
    patch = send(world, "PATCH", path(TENANT_A, agent_id), "viewer_a", {"enabled": False})
    assert patch.status_code == 403
    assert send(world, "GET", path(TENANT_A, agent_id), "owner_a").json()["enabled"] is True


def test_inactive_user_outsider_and_platform_admin_get_404_or_401(world: World) -> None:
    agent_id = make(world)["id"]
    assert send(world, "GET", path(TENANT_A), "outsider").status_code == 404
    assert send(world, "GET", path(TENANT_A), "admin").status_code == 404  # no special standing
    assert send(world, "GET", path(TENANT_A, agent_id), "inactive").status_code == 401


# ------------------------------------------------------------------------------ tenant isolation


def test_an_agent_of_another_tenant_is_invisible_and_untouchable(world: World) -> None:
    agent_id = make(world)["id"]  # in tenant A
    # member_a also manages tenant B, but A's agent does not exist there.
    assert send(world, "GET", path(TENANT_B, agent_id), "member_a").status_code == 404
    assert send(world, "GET", path(TENANT_B), "member_a").json() == []
    patch = send(world, "PATCH", path(TENANT_B, agent_id), "member_a", {"name": "Hijacked"})
    assert patch.status_code == 404
    assert send(world, "GET", path(TENANT_A, agent_id), "owner_a").json()["name"] == "Support"
    # The same 404 as an id that never existed: existence is not revealed.
    missing = send(world, "GET", path(TENANT_B, uuid4()), "member_a")
    assert missing.content == send(world, "GET", path(TENANT_B, agent_id), "member_a").content


def test_each_tenant_lists_only_its_own_agents(world: World) -> None:
    a = make(world)["id"]
    b = make(world, "member_a", TENANT_B)["id"]
    assert [x["id"] for x in send(world, "GET", path(TENANT_A), "owner_a").json()] == [a]
    assert [x["id"] for x in send(world, "GET", path(TENANT_B), "member_a").json()] == [b]


def test_a_tenant_the_caller_does_not_belong_to_is_404_even_for_writes(world: World) -> None:
    assert send(world, "POST", path(TENANT_B), "outsider", BODY).status_code == 404
    assert send(world, "POST", path(MISSING_TENANT), "owner_a", BODY).status_code == 404


def test_malformed_ids_are_404_without_echoing_input(world: World) -> None:
    response = send(world, "GET", path(TENANT_A, "not-a-uuid"), "owner_a")
    assert response.status_code == 404 and "not-a-uuid" not in response.text


# ---------------------------------------------------------------------------------- fail closed


def test_without_a_repository_the_api_answers_503_and_stores_nothing() -> None:
    w = build_world()  # no repository override: the default provider
    response = send(w, "GET", path(TENANT_A), "owner_a")
    assert response.status_code == 503 and response.json() == {"detail": "Service unavailable"}
    assert send(w, "POST", path(TENANT_A), "viewer_a", BODY).status_code in (403, 503)
