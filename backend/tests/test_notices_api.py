"""What a person has seen of the notifications, over HTTP (``nt1_0001``)."""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.core.security.contracts import TenantPrincipal
from app.notices import Kind, NoticeState
from tests.rbac_support import TENANT_A, World, build_world

NOTICES = f"/api/v1/client/tenants/{TENANT_A}/notices"
START = datetime(2027, 1, 1, tzinfo=UTC)


class Marks:
    """Answers with what it was given: the rules are the database's (``test_pg_notices``)."""

    def state(self, principal: TenantPrincipal) -> NoticeState:
        return NoticeState(read_until=START, read=[], off=[])

    def read(
        self, principal: TenantPrincipal, until: datetime | None, ids: Sequence[UUID]
    ) -> NoticeState:
        return NoticeState(read_until=until or START, read=list(ids), off=[])

    def choose(self, principal: TenantPrincipal, off: Sequence[Kind]) -> NoticeState:
        return NoticeState(read_until=START, read=[], off=list(off))


@pytest.fixture
def world() -> World:
    return build_world()


def send(world: World, method: str, path: str, body: object, user: str = "member_a") -> Any:
    headers = {"Authorization": f"Bearer {world.tokens[user]}"}
    return world.client.request(method, NOTICES + path, json=body, headers=headers)


def test_a_member_reads_and_changes_their_marks(world: World) -> None:
    assert world.get(NOTICES, world.tokens["member_a"]).status_code == 503  # nothing installed
    world.app.state.notices = Marks()
    reply = world.get(NOTICES, world.tokens["member_a"])
    assert reply.json() == {"read_until": "2027-01-01T00:00:00Z", "read": [], "off": []}
    assert reply.headers["cache-control"] == "no-store"
    one = str(uuid4())
    assert send(world, "POST", "/read", {"ids": [one]}).json()["read"] == [one]
    later = "2027-01-02T10:00:00.123456Z"
    assert send(world, "POST", "/read", {"until": later}).json()["read_until"] == later
    assert send(world, "PUT", "/choices", {"off": ["failed"]}).json()["off"] == ["failed"]
    assert send(world, "POST", "/read", {}, user="outsider").status_code == 404


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("PUT", "/choices", {"off": ["approval"]}),
        ("PUT", "/choices", {}),
        ("POST", "/read", {"until": "2027-01-02T10:00:00"}),  # no time zone
        ("POST", "/read", {"ids": ["x"]}),
        ("POST", "/read", {"ids": [str(uuid4())] * 201}),
        ("POST", "/read", {"ids": [], "user_id": str(uuid4())}),
    ],
)
def test_anything_else_is_refused(world: World, method: str, path: str, body: object) -> None:
    world.app.state.notices = Marks()
    assert send(world, method, path, body).status_code == 422
