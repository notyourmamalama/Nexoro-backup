"""Who may designate a coordinator: the owner only, on create and on update, within the caller's own
tenant. Over the real HTTP routes, RBAC guards and tenant resolution (in-memory agents)."""

from uuid import UUID

import pytest

from app.agents.repository import InMemoryAgentRepository
from app.api.client.agents import get_agent_repository
from app.core.security.contracts import TenantRole
from tests.rbac_support import TENANT_A, TENANT_B, World, build_world
from tests.test_agents import BODY, MEMBER_A, make, path, send


@pytest.fixture
def world() -> World:
    w = build_world()
    repository = InMemoryAgentRepository()
    w.app.dependency_overrides[get_agent_repository] = lambda: repository
    w.memberships.add(MEMBER_A, TENANT_B, TenantRole.MEMBER)  # a member of B, never its owner
    return w


LEAD = {**BODY, "name": "Lead", "coordinator": True}


def test_only_the_owner_can_create_a_coordinator(world: World) -> None:
    for user, expected in (("owner_a", 201), ("member_a", 403), ("viewer_a", 403), (None, 401)):
        assert send(world, "POST", path(TENANT_A), user, LEAD).status_code == expected, user
    listed = send(world, "GET", path(TENANT_A), "owner_a").json()
    assert [a["coordinator"] for a in listed] == [True]  # only the owner's agent exists


def test_a_member_can_still_create_an_ordinary_agent_but_never_a_coordinator(world: World) -> None:
    ordinary = send(world, "POST", path(TENANT_A), "member_a", BODY)
    assert ordinary.status_code == 201 and ordinary.json()["coordinator"] is False
    explicit_false = send(world, "POST", path(TENANT_A), "member_a", {**BODY, "coordinator": False})
    assert explicit_false.status_code == 201 and explicit_false.json()["coordinator"] is False


@pytest.mark.parametrize("flag", [True, False])
def test_promotion_and_demotion_are_owner_only(world: World, flag: bool) -> None:
    agent = make(world)["id"]
    if not flag:
        promoted = send(world, "PATCH", path(TENANT_A, agent), "owner_a", {"coordinator": True})
        assert promoted.status_code == 200
    for user in ("member_a", "viewer_a"):
        refused = send(world, "PATCH", path(TENANT_A, agent), user, {"coordinator": flag})
        assert refused.status_code == 403, user
    still = send(world, "GET", path(TENANT_A, agent), "owner_a").json()["coordinator"]
    assert still is (not flag)  # the refused change was not applied
    changed = send(world, "PATCH", path(TENANT_A, agent), "owner_a", {"coordinator": flag})
    assert changed.status_code == 200 and changed.json()["coordinator"] is flag


def test_a_member_can_edit_other_fields_of_a_coordinator_without_touching_the_designation(
    world: World,
) -> None:
    agent = send(world, "POST", path(TENANT_A), "owner_a", LEAD).json()["id"]
    edited = send(world, "PATCH", path(TENANT_A, agent), "member_a", {"description": "new"})
    assert edited.status_code == 200
    assert edited.json()["description"] == "new" and edited.json()["coordinator"] is True


def test_no_one_changes_a_coordinator_across_tenants(world: World) -> None:
    theirs = make(world, "member_a", TENANT_B)["id"]  # an ordinary agent of tenant B
    patch = {"coordinator": True}
    # the owner of A is no member of B: neither tenant's path reaches B's agent
    assert send(world, "PATCH", path(TENANT_B, theirs), "owner_a", patch).status_code in (403, 404)
    assert send(world, "PATCH", path(TENANT_A, theirs), "owner_a", patch).status_code == 404
    assert send(world, "POST", path(TENANT_B), "owner_a", LEAD).status_code in (403, 404)
    # a member of B is not an owner there, whatever their standing elsewhere
    assert send(world, "PATCH", path(TENANT_B, theirs), "member_a", patch).status_code == 403
    assert send(world, "POST", path(TENANT_B), "member_a", LEAD).status_code == 403
    still = send(world, "GET", path(TENANT_B, theirs), "member_a").json()
    assert still["coordinator"] is False


def test_a_tenant_or_id_in_the_body_cannot_redirect_a_designation(world: World) -> None:
    other = UUID(int=1)
    body = {**LEAD, "tenant_id": str(TENANT_B), "id": str(other)}
    assert send(world, "POST", path(TENANT_A), "owner_a", body).status_code == 422
