"""The team page over HTTP (S10-T02): owners only, fixed answers, and a stand-in for Supabase."""

import json
import logging
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr

from app.admin.invites import Account, InviteError, SupabaseInviter
from app.core.security.contracts import PermissionDeniedError, TenantPrincipal, TenantRole
from tests.rbac_support import TENANT_A, TENANT_B, USER_ID, World, build_world

URL = f"/api/v1/client/tenants/{TENANT_A}/members"
KEY = "service-role-key-synthetic-0123456789"
ANN, BEN, NEW = uuid4(), uuid4(), uuid4()


class Store:
    def __init__(self) -> None:
        self.roles = {USER_ID: "owner", ANN: "member", BEN: "viewer"}
        self.calls: list[tuple[Any, ...]] = []
        self.answers: dict[str, str] = {}

    def _owner(self, who: TenantPrincipal, *call: Any) -> str:
        if who.tenant.role is not TenantRole.OWNER:
            raise PermissionDeniedError
        self.calls.append(call)
        return self.answers.get(call[0], "ok")

    def read(self, who: TenantPrincipal) -> dict[str, Any]:
        self._owner(who, "read")
        row = {"action": "added", "role": "member", "at": "2027-01-02T00:00:00+00:00"}
        return {
            "people": [{"user_id": str(u), "role": r} for u, r in self.roles.items()],
            "history": [row | {"user_id": str(ANN), "by": str(USER_ID)}],
        }

    def record_invite(self, who: TenantPrincipal, user: UUID | None) -> str:
        return self._owner(who, "invite", user)

    def add(self, who: TenantPrincipal, user: UUID, role: str) -> str:
        return self._owner(who, "add", user, role)

    def change(self, who: TenantPrincipal, user: UUID, role: str | None) -> str:
        return self._owner(who, "change", user, role)


class SignIn:
    """The sign-in service: one address per account; ``ben`` has not opened the invitation yet."""

    def __init__(self) -> None:
        self.accounts = [
            Account(USER_ID, "me@a.example", True),
            Account(ANN, "ann@a.example", True),
            Account(BEN, "ben@a.example", False),
        ]
        self.sent: list[str] = []
        self.down: str | None = None
        self.asked = 0

    def invite(self, email: str) -> UUID:
        known = self.find(email)
        if known and known.confirmed:
            raise InviteError("exists")
        self.sent.append(email)
        return known.user_id if known else NEW

    def find(self, email: str) -> Account | None:
        self._up()
        return next((a for a in self.accounts if a.email == email), None)

    def account(self, user: UUID) -> Account | None:
        self._up()
        return next((a for a in self.accounts if a.user_id == user), None)

    def _up(self) -> None:
        self.asked += 1
        if self.down:
            raise InviteError(self.down)  # type: ignore[arg-type]


class Team:
    def __init__(self) -> None:
        self.world: World = build_world()
        self.store, self.signin = Store(), SignIn()
        self.world.app.state.members = self.store
        self.world.app.state.owner_inviter = self.signin

    def send(
        self, method: str, path: str = "", body: object = None, who: str | None = "owner_a"
    ) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self.world.tokens[who]}"} if who else {}
        return self.world.client.request(method, URL + path, json=body, headers=headers)


@pytest.fixture
def team() -> Team:
    return Team()


CALLS = [
    ("GET", "", None),
    ("POST", "", {"email": "new@a.example", "role": "member"}),
    ("POST", f"/{BEN}/resend", None),
    ("PUT", f"/{ANN}", {"role": "viewer"}),
    ("PUT", f"/{ANN}", {"role": "owner"}),
    ("DELETE", f"/{ANN}", None),
]


@pytest.mark.parametrize(("method", "path", "body"), CALLS)
def test_only_an_owner_of_this_workspace_may(
    team: Team, method: str, path: str, body: object
) -> None:
    wanted = {None: 401, "member_a": 403, "viewer_a": 403, "outsider": 404, "admin": 404}
    for who, status in wanted.items():
        assert team.send(method, path, body, who).status_code == status, who
    assert team.store.calls == [] and team.signin.sent == [] and team.signin.asked == 0
    done = team.send(method, path, body)
    assert done.status_code in (200, 201, 204) and done.headers["cache-control"] == "no-store"
    other = URL.replace(str(TENANT_A), str(TENANT_B))
    headers = {"Authorization": f"Bearer {team.world.tokens['owner_a']}"}
    assert team.world.client.request(method, other + path, json=body, headers=headers).status_code in (403, 404)  # fmt: skip  # noqa: E501


def test_the_list_shows_who_is_in_and_who_has_not_come_yet(team: Team) -> None:
    body = team.send("GET").json()
    assert [(p["email"], p["role"], p["state"]) for p in body["people"]] == [
        ("me@a.example", "owner", "active"),
        ("ann@a.example", "member", "active"),
        ("ben@a.example", "viewer", "invited"),
    ]
    (row,) = body["history"]
    assert (row["email"], row["by_email"], row["action"]) == (
        "ann@a.example",
        "me@a.example",
        "added",
    )
    assert body["can_invite"] is True


def test_the_list_works_without_the_sign_in_service(team: Team) -> None:
    team.signin.down = "unavailable"
    people = team.send("GET").json()["people"]
    assert [(p["email"], p["state"]) for p in people] == [(None, None)] * 3
    team.world.app.state.owner_inviter = None
    body = team.send("GET").json()
    assert body["can_invite"] is False and len(body["people"]) == 3
    invite = {"email": "new@a.example", "role": "member"}
    assert team.send("POST", "", invite).status_code == 503
    assert team.send("DELETE", f"/{ANN}").status_code == 204  # ending access needs nobody else


def test_an_invitation_is_counted_then_sent_then_the_person_is_added(team: Team) -> None:
    done = team.send("POST", "", {"email": " New@A.Example ", "role": "viewer"})
    assert done.json() == {"user_id": str(NEW), "emailed": True}
    assert team.signin.sent == ["new@a.example"]
    assert team.store.calls == [("invite", None), ("add", NEW, "viewer")]


def test_an_address_with_an_account_is_added_and_the_owner_learns_no_email_went_out(
    team: Team,
) -> None:
    elsewhere = uuid4()
    team.signin.accounts.append(Account(elsewhere, "x@b.example", True))
    done = team.send("POST", "", {"email": "x@b.example", "role": "member"})
    assert done.json() == {"user_id": str(elsewhere), "emailed": False}
    assert team.signin.sent == [] and team.store.calls[-1] == ("add", elsewhere, "member")


@pytest.mark.parametrize("word", ["limit", "full"])
def test_over_a_limit_no_email_is_sent(team: Team, word: str) -> None:
    team.store.answers["invite"] = word
    done = team.send("POST", "", {"email": "new@a.example", "role": "member"})
    assert (done.status_code, done.json()["detail"]) == (409, word)
    assert team.signin.sent == [] and team.store.calls == [("invite", None)]


@pytest.mark.parametrize("word", ["exists", "refused", "full"])
def test_a_person_who_cannot_be_added_is_refused_with_a_fixed_word(team: Team, word: str) -> None:
    team.store.answers["add"] = word
    done = team.send("POST", "", {"email": "ann@a.example", "role": "member"})
    assert (done.status_code, done.json()["detail"]) == (409, word)


@pytest.mark.parametrize(("reason", "status"), [("rejected", 409), ("unavailable", 502)])
def test_when_the_email_is_not_sent_nobody_is_added(team: Team, reason: str, status: int) -> None:
    team.signin.down = reason
    done = team.send("POST", "", {"email": "new@a.example", "role": "member"})
    assert done.status_code == status and "new@a" not in done.text
    assert team.store.calls == [("invite", None)]


@pytest.mark.parametrize(
    "body",
    [
        {"email": "new@a.example", "role": "owner"},
        {"email": "new@a.example"},
        {"email": "not an address", "role": "member"},
        {"email": "new@a.example", "role": "member", "user_id": str(ANN)},
    ],
)
def test_a_bad_invitation_is_refused_before_anything_happens(team: Team, body: object) -> None:
    done = team.send("POST", "", body)
    assert done.status_code == 422 and "new@a" not in done.text
    assert team.store.calls == [] and team.signin.asked == 0


def test_send_again_goes_only_to_a_person_here_who_has_not_come_yet(team: Team) -> None:
    assert team.send("POST", f"/{BEN}/resend").status_code == 204
    assert team.signin.sent == ["ben@a.example"]
    active = team.send("POST", f"/{ANN}/resend")
    assert (active.status_code, active.json()["detail"]) == (409, "already_active")
    team.store.answers["invite"] = "unknown"  # not in this workspace: nobody is asked about them
    asked = team.signin.asked
    assert team.send("POST", f"/{uuid4()}/resend").status_code == 404
    assert team.signin.asked == asked and team.signin.sent == ["ben@a.example"]


def test_only_somebody_who_has_signed_in_becomes_an_owner(team: Team) -> None:
    early = team.send("PUT", f"/{BEN}", {"role": "owner"})
    assert (early.status_code, early.json()["detail"]) == (409, "not_signed_in_yet")
    asked = team.signin.asked
    assert team.send("PUT", f"/{uuid4()}", {"role": "owner"}).status_code == 404
    assert team.signin.asked == asked  # a stranger's account is never looked up
    assert not [c for c in team.store.calls if c[0] == "change"]
    assert team.send("PUT", f"/{ANN}", {"role": "owner"}).status_code == 204
    assert team.store.calls[-1] == ("change", ANN, "owner")


def test_the_last_owner_and_an_unknown_person(team: Team) -> None:
    team.store.answers["change"] = "last_owner"
    for done in (
        team.send("DELETE", f"/{USER_ID}"),
        team.send("PUT", f"/{USER_ID}", {"role": "viewer"}),
    ):
        assert (done.status_code, done.json()["detail"]) == (409, "last_owner")
    team.store.answers["change"] = "unknown"
    assert team.send("DELETE", f"/{uuid4()}").status_code == 404
    assert team.send("DELETE", "/not-an-id").status_code == 422


# --- the two new Supabase calls against a stand-in transport ----------------------------------


def over(handler: Any) -> SupabaseInviter:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return SupabaseInviter("https://p.supabase.co/", SecretStr(KEY), None, client)


def test_an_account_is_read_by_id_and_found_by_its_exact_address_only() -> None:
    seen: list[httpx.Request] = []
    ann = {"id": str(ANN), "email": "ann@a.example", "email_confirmed_at": "2027-01-01T00:00:00Z"}
    near = {"id": str(BEN), "email": "xann@a.example"}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/auth/v1/admin/users":
            return httpx.Response(200, json={"users": [near, ann]})
        found = {str(ANN): ann, str(BEN): near}.get(request.url.path.rsplit("/", 1)[1])
        return httpx.Response(200, json=found) if found else httpx.Response(404, json={})

    service = over(handler)
    assert service.account(ANN) == Account(ANN, "ann@a.example", True)
    assert service.account(BEN) == Account(BEN, "xann@a.example", False)
    assert service.account(uuid4()) is None
    assert service.find("ann@a.example") == Account(ANN, "ann@a.example", True)
    assert seen[-1].url.params["filter"] == "ann@a.example"
    assert service.find("nn@a.example") is None  # only part of an address
    assert {r.method for r in seen} == {"GET"} and {r.url.host for r in seen} == {"p.supabase.co"}
    assert all(r.headers["apikey"] == KEY for r in seen)


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(500, text=KEY),
        httpx.Response(401, json={"msg": KEY}),
        httpx.Response(200, text="<html>"),
        httpx.Response(200, json=[1]),
    ],
)
def test_any_other_answer_is_unavailable_and_nothing_of_it_is_repeated(
    answer: httpx.Response, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        for call in (lambda s: s.account(ANN), lambda s: s.find("ann@a.example")):
            with pytest.raises(InviteError) as caught:
                call(over(lambda request: answer))
            assert caught.value.reason == "unavailable" and KEY not in repr(caught.value)
    assert KEY not in caplog.text


def test_a_broken_account_record_is_unavailable() -> None:
    for broken in ({"id": "x", "email": "a@b.example"}, {"email": "a@b.example"}, {}):
        body = json.dumps(broken).encode()
        with pytest.raises(InviteError):
            over(lambda request, b=body: httpx.Response(200, content=b)).account(ANN)
