"""The workspace name and the staff list over HTTP (``wn1_0001``): who may, a clean name, and what
staff are told when a name could not be stored."""

from uuid import UUID, uuid4

import pytest

from app.admin import name_sql
from app.core.security.contracts import PermissionDeniedError, TenantPrincipal, TenantRole
from app.workspace_names import UNCLEAN, clean
from tests.rbac_support import ADMIN_ID, TENANT_A, World, build_world
from tests.test_admin_tenants_api import Recorder

ADMIN = "/api/v1/admin/tenants"
PROFILE = f"/api/v1/client/tenants/{TENANT_A}/profile"


class Names:
    def __init__(self) -> None:
        self.name: str | None = None

    def read(self, principal: TenantPrincipal) -> str | None:
        return self.name

    def rename(self, principal: TenantPrincipal, name: str) -> None:
        if principal.tenant.role is not TenantRole.OWNER:
            raise PermissionDeniedError
        self.name = name


class Staff(Recorder):
    def __init__(self) -> None:
        super().__init__()
        self.named: list[tuple[UUID, UUID, str]] = []
        self.asked: list[tuple[object, ...]] = []
        self.fail_name = False

    def set_name(self, staff: UUID, tenant: UUID, name: str) -> None:
        if self.fail_name:
            raise RuntimeError("no")
        self.named.append((staff, tenant, name))

    def list_tenants(self, *args: object) -> dict[str, object]:
        self.asked.append(args)
        row = {"id": str(TENANT_A), "name": None, "status": "active"}
        return {
            "active": 1,
            "suspended": 0,
            "tenants": [row | {"created_at": "2027-01-01T00:00:00+00:00"}],
        }


@pytest.fixture
def world() -> World:
    return build_world()


def send(world: World, method: str, url: str, user: str | None, body: object = None) -> int:
    headers = {"Authorization": f"Bearer {world.tokens[user]}"} if user else {}
    return world.client.request(method, url, json=body, headers=headers).status_code


def test_members_read_the_name_and_only_the_owner_changes_it(world: World) -> None:
    assert send(world, "GET", PROFILE, "owner_a") == 503  # nothing installed
    names = world.app.state.workspace_names = Names()
    for user in ("owner_a", "member_a", "viewer_a"):
        assert world.get(PROFILE, world.tokens[user]).json() == {"name": None}
    assert send(world, "GET", PROFILE, None) == 401
    for user in ("outsider", "admin"):
        assert send(world, "GET", PROFILE, user) == 404
        assert send(world, "PUT", PROFILE, user, {"name": "x1"}) == 404
    for user in ("member_a", "viewer_a"):
        assert send(world, "PUT", PROFILE, user, {"name": "x1"}) == 403
    assert names.name is None
    assert send(world, "PUT", PROFILE, "owner_a", {"name": "  Acme & Söhne "}) == 204
    assert names.name == "Acme & Söhne"


@pytest.mark.parametrize(
    "name", ["", "   ", "x" * 81, "a\nb", "a\x00b", "a\u202eb", "a\u200bb", "!!!", "\u200d", 7]
)
def test_an_unclean_name_is_refused_everywhere(world: World, name: object) -> None:
    repo = world.app.state.admin_tenants = Staff()
    names = world.app.state.workspace_names = Names()
    assert send(world, "PUT", PROFILE, "owner_a", {"name": name}) == 422
    assert send(world, "PUT", f"{ADMIN}/{TENANT_A}/name", "admin", {"name": name}) == 422
    body = {"owner_user_id": str(uuid4()), "name": name}
    assert send(world, "POST", ADMIN, "admin", body) == 422
    assert names.name is None and repo.named == [] and repo.calls == []


def test_the_api_and_the_database_refuse_the_same_characters() -> None:
    assert UNCLEAN == name_sql.UNCLEAN
    assert clean(" नमस्ते 👩‍💻 ") == "नमस्ते 👩‍💻"


def test_only_staff_name_and_list_clients(world: World) -> None:
    repo = world.app.state.admin_tenants = Staff()
    rename = f"{ADMIN}/{TENANT_A}/name"
    assert send(world, "GET", ADMIN, None) == 401
    for user in ("owner_a", "member_a", "viewer_a", "outsider"):
        assert send(world, "GET", ADMIN, user) == 403
        assert send(world, "PUT", rename, user, {"name": "Acme"}) == 403
    assert repo.named == [] and repo.asked == []
    assert send(world, "PUT", rename, "admin", {"name": "Acme"}) == 204
    assert repo.named == [(ADMIN_ID, TENANT_A, "Acme")]
    found = world.get(ADMIN, world.tokens["admin"]).json()
    assert found["tenants"][0]["name"] is None and found["active"] == 1
    query = f"?status=suspended&tenant_id={TENANT_A}&limit=5&offset=10"
    assert send(world, "GET", ADMIN + query, "admin") == 200
    assert repo.asked == [(ADMIN_ID, None, None, 50, 0), (ADMIN_ID, "suspended", TENANT_A, 5, 10)]
    for bad in ("?limit=0", "?limit=101", "?offset=-1", "?status=deleted", "?tenant_id=x"):
        assert send(world, "GET", ADMIN + bad, "admin") == 422


def test_a_new_client_gets_its_name_and_a_failed_name_keeps_the_client(world: World) -> None:
    repo = world.app.state.admin_tenants = Staff()
    headers = {"Authorization": f"Bearer {world.tokens['admin']}"}
    body = {"owner_user_id": str(uuid4()), "name": "Acme"}
    made = world.client.post(ADMIN, json=body, headers=headers)
    assert made.json() == {"tenant_id": str(repo.tenant), "name_saved": True}
    assert repo.named == [(ADMIN_ID, repo.tenant, "Acme")]
    repo.fail_name = True
    made = world.client.post(ADMIN, json=body, headers=headers)
    assert made.status_code == 201 and made.json()["name_saved"] is False
    assert len(repo.enrolled) == 2  # still served by the worker
