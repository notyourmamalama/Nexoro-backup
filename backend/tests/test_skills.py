"""Skills and assignments over HTTP (offline): CRUD, versioning, authorization, tenant isolation."""

from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import Response

from app.agents.repository import InMemoryAgentRepository
from app.api.client.agents import get_agent_repository
from app.api.client.skills import get_skill_repository
from app.core.security.contracts import TenantRole
from app.skills.contracts import MAX_CONTRACT_BYTES
from app.skills.repository import InMemoryRepository
from tests.rbac_support import MISSING_TENANT, TENANT_A, TENANT_B, World, build_world

MEMBER_A = UUID("00000000-0000-4000-8000-000000000011")  # member_a in tests.rbac_support
CONTRACT = {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]}
VERSION = {
    "instructions": "Summarize the text.",
    "required_tools": [{"name": "web.search"}],
    "input_schema": CONTRACT,
    "output_schema": CONTRACT,
}
SKILL = {"name": "Summarize", "description": "Short summaries", **VERSION}


def base(tenant: UUID | str) -> str:
    return f"/api/v1/client/tenants/{tenant}"


@pytest.fixture
def world() -> World:
    w = build_world()
    agents, skills = InMemoryAgentRepository(), InMemoryRepository()
    w.app.dependency_overrides[get_agent_repository] = lambda: agents
    w.app.dependency_overrides[get_skill_repository] = lambda: skills
    w.memberships.add(MEMBER_A, TENANT_B, TenantRole.MEMBER)  # a manager of tenant B too
    return w


def send(w: World, method: str, url: str, user: str | None, body: object = None) -> Response:
    headers = {"Authorization": f"Bearer {w.tokens[user]}"} if user else {}
    response: Response = w.client.request(method, url, headers=headers, json=body)
    return response


def skill(
    w: World, user: str = "owner_a", tenant: UUID = TENANT_A, **changes: Any
) -> dict[str, Any]:
    response = send(w, "POST", f"{base(tenant)}/skills", user, {**SKILL, **changes})
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()
    return created


def agent(w: World, user: str = "owner_a", tenant: UUID = TENANT_A) -> str:
    body = {"name": "A", "instructions": "x"}
    response = send(w, "POST", f"{base(tenant)}/agents", user, body)
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def assign(
    w: World,
    agent_id: str,
    skill_id: str,
    version: int = 1,
    user: str = "owner_a",
    tenant: UUID = TENANT_A,
) -> Response:
    return send(
        w,
        "POST",
        f"{base(tenant)}/agents/{agent_id}/skills",
        user,
        {"skill_id": skill_id, "version": version},
    )


# ------------------------------------------------------------------------------------ CRUD


def test_create_read_list_and_update_metadata(world: World) -> None:
    created = skill(world)
    assert created["latest_version"] == 1 and created["enabled"] is True
    assert created["latest"]["version"] == 1 and created["latest"]["required_tools"] == [
        {"name": "web.search"}
    ]
    assert "tenant_id" not in created and "tenant_id" not in created["latest"]
    sid = created["id"]
    assert send(world, "GET", f"{base(TENANT_A)}/skills/{sid}", "viewer_a").json() == created
    listed = send(world, "GET", f"{base(TENANT_A)}/skills", "viewer_a").json()
    assert [s["id"] for s in listed] == [sid] and "latest" not in listed[0]

    patched = send(
        world,
        "PATCH",
        f"{base(TENANT_A)}/skills/{sid}",
        "member_a",
        {"name": "Brief", "enabled": False},
    )
    assert patched.status_code == 200
    assert patched.json()["name"] == "Brief" and patched.json()["enabled"] is False
    assert patched.json()["latest_version"] == 1  # metadata never makes a version
    after = send(world, "GET", f"{base(TENANT_A)}/skills/{sid}", "owner_a").json()
    assert after["latest"] == created["latest"]  # and never changes behaviour


def test_responses_are_not_cached(world: World) -> None:
    assert (
        send(world, "GET", f"{base(TENANT_A)}/skills", "owner_a").headers["cache-control"]
        == "no-store"
    )


# ------------------------------------------------------------------------------- versioning


def test_a_new_version_is_immutable_history_and_does_not_touch_the_old_one(world: World) -> None:
    sid = skill(world)["id"]
    v2 = send(
        world,
        "POST",
        f"{base(TENANT_A)}/skills/{sid}/versions",
        "member_a",
        {**VERSION, "instructions": "Be terse."},
    )
    assert v2.status_code == 201 and v2.json()["version"] == 2
    assert (
        send(world, "GET", f"{base(TENANT_A)}/skills/{sid}", "owner_a").json()["latest_version"]
        == 2
    )
    v1 = send(world, "GET", f"{base(TENANT_A)}/skills/{sid}/versions/1", "viewer_a").json()
    assert v1["instructions"] == "Summarize the text."  # version 1 is exactly as published
    assert (
        send(world, "GET", f"{base(TENANT_A)}/skills/{sid}/versions/2", "viewer_a").json()
        == v2.json()
    )
    assert (
        send(world, "GET", f"{base(TENANT_A)}/skills/{sid}/versions/3", "viewer_a").status_code
        == 404
    )
    assert (
        send(world, "GET", f"{base(TENANT_A)}/skills/{sid}/versions/0", "viewer_a").status_code
        == 404
    )


def test_an_assignment_stays_on_its_version_when_a_newer_one_is_published(world: World) -> None:
    sid, aid = skill(world)["id"], agent(world)
    assert assign(world, aid, sid, 1).status_code == 201
    send(
        world,
        "POST",
        f"{base(TENANT_A)}/skills/{sid}/versions",
        "owner_a",
        {**VERSION, "instructions": "Changed behaviour."},
    )
    send(world, "PATCH", f"{base(TENANT_A)}/skills/{sid}", "owner_a", {"name": "Renamed"})
    [item] = send(world, "GET", f"{base(TENANT_A)}/agents/{aid}/skills", "viewer_a").json()
    assert item["version"] == 1 and item["skill"]["instructions"] == "Summarize the text."
    assert item["skill_name"] == "Renamed"  # the name is metadata; the behaviour is pinned


def test_moving_to_a_newer_version_is_remove_then_assign(world: World) -> None:
    sid, aid = skill(world)["id"], agent(world)
    assign(world, aid, sid, 1)
    send(world, "POST", f"{base(TENANT_A)}/skills/{sid}/versions", "owner_a", VERSION)
    assert (
        assign(world, aid, sid, 2).status_code == 409
    )  # same skill, another version: still a duplicate
    assert (
        send(world, "DELETE", f"{base(TENANT_A)}/agents/{aid}/skills/{sid}", "owner_a").status_code
        == 204
    )
    assert assign(world, aid, sid, 2).json()["version"] == 2


# ------------------------------------------------------------------------------ assignments


def test_an_agent_can_have_several_skills_and_a_skill_many_agents(world: World) -> None:
    s1, s2 = skill(world)["id"], skill(world, name="Translate")["id"]
    a1, a2 = agent(world), agent(world)
    for aid, sid in ((a1, s1), (a1, s2), (a2, s1)):
        assert assign(world, aid, sid).status_code == 201
    first = send(world, "GET", f"{base(TENANT_A)}/agents/{a1}/skills", "viewer_a").json()
    assert {i["skill_id"] for i in first} == {s1, s2}
    second = send(world, "GET", f"{base(TENANT_A)}/agents/{a2}/skills", "viewer_a").json()
    assert [i["skill_id"] for i in second] == [s1]  # one skill, reused


def test_a_duplicate_assignment_is_a_conflict_with_a_generic_body(world: World) -> None:
    sid, aid = skill(world)["id"], agent(world)
    assert assign(world, aid, sid).status_code == 201
    again = assign(world, aid, sid)
    assert again.status_code == 409 and again.json() == {"detail": "Conflict"}
    assert len(send(world, "GET", f"{base(TENANT_A)}/agents/{aid}/skills", "owner_a").json()) == 1


def test_removing_an_assignment(world: World) -> None:
    sid, aid = skill(world)["id"], agent(world)
    assign(world, aid, sid)
    url = f"{base(TENANT_A)}/agents/{aid}/skills/{sid}"
    gone = send(world, "DELETE", url, "member_a")
    assert gone.status_code == 204 and gone.content == b""
    assert send(world, "GET", f"{base(TENANT_A)}/agents/{aid}/skills", "owner_a").json() == []
    assert send(world, "DELETE", url, "member_a").status_code == 404  # nothing left to remove
    assert (
        send(world, "GET", f"{base(TENANT_A)}/skills/{sid}", "owner_a").status_code == 200
    )  # skill stays


def test_a_disabled_skill_takes_no_new_assignments_but_keeps_existing_ones(world: World) -> None:
    sid, other = skill(world)["id"], agent(world)
    aid = agent(world)
    assign(world, other, sid)
    send(world, "PATCH", f"{base(TENANT_A)}/skills/{sid}", "owner_a", {"enabled": False})
    assert assign(world, aid, sid).status_code == 409
    assert len(send(world, "GET", f"{base(TENANT_A)}/agents/{other}/skills", "owner_a").json()) == 1


def test_assigning_something_that_does_not_exist_is_a_404(world: World) -> None:
    sid, aid = skill(world)["id"], agent(world)
    assert assign(world, aid, sid, 2).status_code == 404  # no such version
    assert assign(world, aid, str(uuid4())).status_code == 404  # no such skill
    assert assign(world, str(uuid4()), sid).status_code == 404  # no such agent
    assert assign(world, "not-a-uuid", sid).status_code == 404
    assert assign(world, aid, sid, 0).status_code == 422  # a version number is at least 1


# ---------------------------------------------------------------------------- authorization


def test_every_route_requires_authentication(world: World) -> None:
    sid, aid = skill(world)["id"], agent(world)
    routes = [
        ("POST", f"{base(TENANT_A)}/skills", SKILL),
        ("GET", f"{base(TENANT_A)}/skills", None),
        ("GET", f"{base(TENANT_A)}/skills/{sid}", None),
        ("PATCH", f"{base(TENANT_A)}/skills/{sid}", {"enabled": False}),
        ("POST", f"{base(TENANT_A)}/skills/{sid}/versions", VERSION),
        ("GET", f"{base(TENANT_A)}/skills/{sid}/versions/1", None),
        ("POST", f"{base(TENANT_A)}/agents/{aid}/skills", {"skill_id": sid, "version": 1}),
        ("GET", f"{base(TENANT_A)}/agents/{aid}/skills", None),
        ("DELETE", f"{base(TENANT_A)}/agents/{aid}/skills/{sid}", None),
    ]
    for method, url, body in routes:
        assert send(world, method, url, None, body).status_code == 401, (method, url)


def test_a_viewer_reads_but_cannot_change_anything(world: World) -> None:
    sid, aid = skill(world)["id"], agent(world)
    assign(world, aid, sid)
    assert send(world, "GET", f"{base(TENANT_A)}/skills", "viewer_a").status_code == 200
    assert (
        send(world, "GET", f"{base(TENANT_A)}/agents/{aid}/skills", "viewer_a").status_code == 200
    )
    writes = [
        ("POST", f"{base(TENANT_A)}/skills", SKILL),
        ("PATCH", f"{base(TENANT_A)}/skills/{sid}", {"enabled": False}),
        ("POST", f"{base(TENANT_A)}/skills/{sid}/versions", VERSION),
        ("POST", f"{base(TENANT_A)}/agents/{aid}/skills", {"skill_id": sid, "version": 1}),
        ("DELETE", f"{base(TENANT_A)}/agents/{aid}/skills/{sid}", None),
    ]
    for method, url, body in writes:
        assert send(world, method, url, "viewer_a", body).status_code == 403, (method, url)
    assert len(send(world, "GET", f"{base(TENANT_A)}/agents/{aid}/skills", "owner_a").json()) == 1


def test_outsiders_admins_and_inactive_users_are_refused(world: World) -> None:
    sid = skill(world)["id"]
    assert send(world, "GET", f"{base(TENANT_A)}/skills/{sid}", "outsider").status_code == 404
    assert send(world, "GET", f"{base(TENANT_A)}/skills", "admin").status_code == 404  # no standing
    assert send(world, "POST", f"{base(TENANT_A)}/skills", "outsider", SKILL).status_code == 404
    assert send(world, "GET", f"{base(TENANT_A)}/skills", "inactive").status_code == 401


def test_without_a_repository_the_skill_routes_answer_503() -> None:
    w = build_world()  # no overrides: nothing installed
    response = send(w, "GET", f"{base(TENANT_A)}/skills", "owner_a")
    assert response.status_code == 503 and response.json() == {"detail": "Service unavailable"}


# ------------------------------------------------------------------------- tenant isolation


def test_a_skill_of_another_tenant_is_invisible_and_untouchable(world: World) -> None:
    sid = skill(world)["id"]  # tenant A
    other = f"{base(TENANT_B)}/skills"  # member_a manages tenant B as well
    assert send(world, "GET", f"{other}/{sid}", "member_a").status_code == 404
    assert send(world, "GET", other, "member_a").json() == []
    assert (
        send(world, "PATCH", f"{other}/{sid}", "member_a", {"name": "Hijacked"}).status_code == 404
    )
    assert send(world, "POST", f"{other}/{sid}/versions", "member_a", VERSION).status_code == 404
    assert send(world, "GET", f"{other}/{sid}/versions/1", "member_a").status_code == 404
    missing = send(world, "GET", f"{other}/{uuid4()}", "member_a")
    assert missing.content == send(world, "GET", f"{other}/{sid}", "member_a").content
    intact = send(world, "GET", f"{base(TENANT_A)}/skills/{sid}", "owner_a").json()
    assert intact["name"] == "Summarize" and intact["latest_version"] == 1


def test_a_skill_cannot_be_assigned_across_tenants(world: World) -> None:
    sid_a, aid_a = skill(world)["id"], agent(world)
    sid_b = skill(world, "member_a", TENANT_B)["id"]
    aid_b = agent(world, "member_a", TENANT_B)
    # tenant B's agent with tenant A's skill, and tenant A's agent with tenant B's skill
    assert assign(world, aid_b, sid_a, user="member_a", tenant=TENANT_B).status_code == 404
    assert assign(world, aid_a, sid_b, user="owner_a", tenant=TENANT_A).status_code == 404
    # tenant A's agent addressed through tenant B (member_a manages B)
    assert assign(world, aid_a, sid_b, user="member_a", tenant=TENANT_B).status_code == 404
    for user, tenant, aid in (("owner_a", TENANT_A, aid_a), ("member_a", TENANT_B, aid_b)):
        assert send(world, "GET", f"{base(tenant)}/agents/{aid}/skills", user).json() == []
    # the matching pairs still work
    assert assign(world, aid_a, sid_a).status_code == 201
    assert assign(world, aid_b, sid_b, user="member_a", tenant=TENANT_B).status_code == 201


def test_assignments_of_another_tenants_agent_are_not_listed_or_removable(world: World) -> None:
    sid, aid = skill(world)["id"], agent(world)
    assign(world, aid, sid)
    other = f"{base(TENANT_B)}/agents/{aid}/skills"
    assert send(world, "GET", other, "member_a").status_code == 404
    assert send(world, "DELETE", f"{other}/{sid}", "member_a").status_code == 404
    assert len(send(world, "GET", f"{base(TENANT_A)}/agents/{aid}/skills", "owner_a").json()) == 1


def test_a_tenant_the_caller_does_not_belong_to_is_404_even_for_writes(world: World) -> None:
    assert (
        send(world, "POST", f"{base(MISSING_TENANT)}/skills", "owner_a", SKILL).status_code == 404
    )


# ----------------------------------------------------------------------------- validation


@pytest.mark.parametrize(
    "changes",
    [
        {"name": "  "},
        {"name": "x" * 101},
        {"instructions": ""},
        {"input_schema": {"type": "object", "properties": {"q": {"type": "strin"}}}},
        {"output_schema": {"type": "array"}},
        {
            "input_schema": {
                "type": "object",
                "properties": {"x": {"$ref": "http://evil.example/s"}},
            }
        },
        {"output_schema": {"type": "object", "description": "x" * MAX_CONTRACT_BYTES}},
        {"input_schema": "not an object"},
        {"required_tools": [{"name": "Bad Name"}]},
        {"required_tools": [{"name": "a"}, {"name": "a"}]},
        {"required_tools": [{"name": f"t{i}"} for i in range(21)]},
        {"required_tools": [{"name": "ok", "code": "import os"}]},  # tools are data, never code
        {"required_tools": ["web.search"]},
        {"tenant_id": str(TENANT_B)},  # a body can never choose the tenant
        {"id": str(uuid4())},
        {"latest_version": 9},
    ],
)
def test_invalid_skills_are_refused_and_nothing_is_stored(
    world: World, changes: dict[str, Any]
) -> None:
    assert (
        send(world, "POST", f"{base(TENANT_A)}/skills", "owner_a", {**SKILL, **changes}).status_code
        == 422
    )
    assert send(world, "GET", f"{base(TENANT_A)}/skills", "owner_a").json() == []


def test_a_version_needs_a_complete_valid_body_and_failure_changes_nothing(world: World) -> None:
    sid = skill(world)["id"]
    url = f"{base(TENANT_A)}/skills/{sid}/versions"
    assert send(world, "POST", url, "owner_a", {"instructions": "only this"}).status_code == 422
    bad = {**VERSION, "output_schema": {"type": "object", "properties": {"q": {"type": "nope"}}}}
    assert send(world, "POST", url, "owner_a", bad).status_code == 422
    assert send(world, "POST", url, "owner_a", {**VERSION, "version": 7}).status_code == 422
    assert (
        send(world, "GET", f"{base(TENANT_A)}/skills/{sid}", "owner_a").json()["latest_version"]
        == 1
    )


def test_an_update_cannot_change_the_tenant_id_or_behaviour(world: World) -> None:
    sid = skill(world)["id"]
    for body in ({"tenant_id": str(TENANT_B)}, {"id": str(uuid4())}, {"instructions": "sneaky"}):
        assert (
            send(world, "PATCH", f"{base(TENANT_A)}/skills/{sid}", "owner_a", body).status_code
            == 422
        )
