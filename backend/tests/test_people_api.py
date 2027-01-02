"""The names of a workspace's people over HTTP (``ac1_0001``)."""

from uuid import UUID

import pytest

from app.core.security.contracts import TenantPrincipal
from tests.rbac_support import TENANT_A, World, build_world

PEOPLE = f"/api/v1/client/tenants/{TENANT_A}/people"


class Names:
    def __init__(self) -> None:
        self.stored: dict[UUID, str] = {}

    def names(self, principal: TenantPrincipal) -> dict[str, str]:
        return {str(user): name for user, name in self.stored.items()}

    def rename_me(self, principal: TenantPrincipal, name: str) -> None:
        self.stored[principal.user_id] = name


@pytest.fixture
def world() -> World:
    return build_world()


def put(world: World, user: str, body: object) -> int:
    headers = {"Authorization": f"Bearer {world.tokens[user]}"}
    return world.client.put(f"{PEOPLE}/me", json=body, headers=headers).status_code


def test_every_member_names_only_themselves(world: World) -> None:
    assert world.get(PEOPLE, world.tokens["viewer_a"]).status_code == 503  # nothing installed
    store = world.app.state.people = Names()
    for user in ("owner_a", "member_a", "viewer_a"):
        assert put(world, user, {"name": f"  {user} "}) == 204
    reply = world.get(PEOPLE, world.tokens["viewer_a"])
    assert sorted(reply.json()["names"].values()) == ["member_a", "owner_a", "viewer_a"]
    assert reply.headers["cache-control"] == "no-store"
    assert put(world, "outsider", {"name": "x"}) == 404 and len(store.stored) == 3


@pytest.mark.parametrize(
    "body",
    [{}, {"name": ""}, {"name": "x" * 61}, {"name": "a\nb"}, {"name": "x", "user_id": "other"}],
)
def test_an_unusable_name_is_refused(world: World, body: object) -> None:
    store = world.app.state.people = Names()
    assert put(world, "owner_a", body) == 422 and store.stored == {}
    assert put(world, "owner_a", {"name": "x" * 60}) == 204
