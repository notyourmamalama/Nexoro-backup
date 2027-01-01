"""Inviting a client's owner by email (S8-T07): staff only, no key leak, nothing half-created."""

import json
import logging
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr

from app.admin.invites import InviteError, SupabaseInviter, key_headers
from app.core.config import Settings
from tests.rbac_support import ADMIN_ID, World, build_world

URL = "/api/v1/admin/tenants/invite"
KEY = "service-role-key-synthetic-0123456789"
ROOT = Path(__file__).resolve().parents[2]


class Repo:
    def __init__(self) -> None:
        self.calls: list[tuple[UUID, UUID, str, int | None]] = []
        self.tenant, self.fail = uuid4(), False
        self.enrolled: list[UUID] = []

    def create_tenant(self, staff: UUID, owner: UUID, status: str, limit: int | None) -> UUID:
        if self.fail:
            raise RuntimeError(f"database says no ({KEY})")
        self.calls.append((staff, owner, status, limit))
        return self.tenant

    def set_name(self, staff: UUID, tenant: UUID, name: str) -> None:
        pass

    def enroll_dispatch(self, staff: UUID, tenant: UUID) -> UUID:
        self.enrolled.append(tenant)
        return uuid4()


class Inviter:
    def __init__(self) -> None:
        self.emails: list[str] = []
        self.user, self.error = uuid4(), None

    def invite(self, email: str) -> UUID:
        self.emails.append(email)
        if self.error:
            raise InviteError(self.error)
        return self.user


@pytest.fixture
def world() -> World:
    return build_world()


def post(world: World, who: str | None, body: object):
    headers = {"Authorization": f"Bearer {world.tokens[who]}"} if who else {}
    return world.client.post(URL, json=body, headers=headers)


def test_only_staff_may_invite_and_nobody_else_reaches_the_inviter(world: World) -> None:
    inviter, repo = Inviter(), Repo()
    world.app.state.owner_inviter, world.app.state.admin_tenants = inviter, repo
    body = {"name": "Acme", "email": "owner@client.example"}
    assert post(world, None, body).status_code == 401
    for user in ("owner_a", "member_a", "viewer_a", "outsider"):
        assert post(world, user, body).status_code == 403
    assert inviter.emails == [] and repo.calls == []


def test_staff_invites_then_the_client_is_created_for_the_new_account(world: World) -> None:
    inviter, repo = Inviter(), Repo()
    world.app.state.owner_inviter, world.app.state.admin_tenants = inviter, repo
    response = post(
        world,
        "admin",
        {
            "name": "Acme",
            "email": "  Owner@Client.Example ",
            "status": "suspended",
            "token_limit": 9,
        },
    )
    assert response.status_code == 201
    assert response.json() == {
        "tenant_id": str(repo.tenant),
        "owner_user_id": str(inviter.user),
        "name_saved": True,
    }
    assert inviter.emails == ["owner@client.example"]  # trimmed and lower-cased
    assert repo.calls == [(ADMIN_ID, inviter.user, "suspended", 9)]
    assert repo.enrolled == [repo.tenant]  # the worker is told about the new client


@pytest.mark.parametrize(
    "body",
    [{"email": bad} for bad in ("", "no-at-sign", "a b@c.example", "x@y", "a@b.c")]
    + [
        {"email": "a@b.example", "owner_user_id": str(uuid4())},
        {"email": "a" * 250 + "@b.example"},
    ],
)
def test_a_bad_body_is_refused_before_anything_is_called(
    world: World, body: dict[str, str]
) -> None:
    inviter, repo = Inviter(), Repo()
    world.app.state.owner_inviter, world.app.state.admin_tenants = inviter, repo
    assert post(world, "admin", {"name": "Acme"} | body).status_code == 422
    assert inviter.emails == [] and repo.calls == []


@pytest.mark.parametrize(
    ("reason", "status"), [("exists", 409), ("rejected", 502), ("unavailable", 502)]
)
def test_a_failed_invitation_creates_no_client(world: World, reason: str, status: int) -> None:
    inviter, repo = Inviter(), Repo()
    inviter.error = reason
    world.app.state.owner_inviter, world.app.state.admin_tenants = inviter, repo
    assert post(world, "admin", {"name": "Acme", "email": "o@c.example"}).status_code == status
    assert repo.calls == []


def test_a_failed_creation_names_the_new_user_so_staff_can_retry_and_leaks_nothing(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    inviter, repo = Inviter(), Repo()
    repo.fail = True
    world.app.state.owner_inviter, world.app.state.admin_tenants = inviter, repo
    with caplog.at_level(logging.DEBUG):
        response = post(world, "admin", {"name": "Acme", "email": "o@c.example"})
    assert response.status_code == 502 and str(inviter.user) in response.json()["detail"]
    assert KEY not in response.text and KEY not in caplog.text


def test_with_no_inviter_installed_the_route_answers_503(world: World) -> None:
    world.app.state.owner_inviter, world.app.state.admin_tenants = None, Repo()
    assert post(world, "admin", {"name": "Acme", "email": "o@c.example"}).status_code == 503


# --- the Supabase client against a stand-in transport ---------------------------------------------


def inviter_over(handler, redirect: str | None = None) -> SupabaseInviter:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return SupabaseInviter("https://p.supabase.co/", SecretStr(KEY), redirect, client)


def test_the_invite_call_carries_the_key_the_redirect_and_the_email_and_returns_the_id() -> None:
    seen: list[httpx.Request] = []
    new = uuid4()

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": str(new), "email": "o@c.example"})

    assert inviter_over(handler, "https://app.example/accept-invite").invite("o@c.example") == new
    (request,) = seen
    assert request.url.host == "p.supabase.co" and request.url.path == "/auth/v1/invite"
    assert request.url.params["redirect_to"] == "https://app.example/accept-invite"
    assert json.loads(request.content) == {"email": "o@c.example"}
    assert request.headers["authorization"] == f"Bearer {KEY}" and request.headers["apikey"] == KEY


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        (httpx.Response(422, json={"error_code": "email_exists", "msg": KEY}), "exists"),
        (httpx.Response(422, json={"error_code": "validation_failed"}), "rejected"),
        (httpx.Response(422, text="not json"), "rejected"),
        (httpx.Response(429, json={"msg": KEY}), "unavailable"),
        (httpx.Response(500, text=KEY), "unavailable"),
        (httpx.Response(200, json={"no": "id"}), "unavailable"),
        (httpx.Response(200, text="<html>"), "unavailable"),
    ],
)
def test_each_answer_maps_to_one_reason_and_the_error_carries_no_body(
    response: httpx.Response, reason: str
) -> None:
    with pytest.raises(InviteError) as caught:
        inviter_over(lambda request: response).invite("o@c.example")
    assert caught.value.reason == reason and KEY not in repr(caught.value) + str(caught.value)


def test_a_network_failure_is_unavailable_and_never_echoes_the_request() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url} with {KEY}")

    with pytest.raises(InviteError) as caught:
        inviter_over(boom).invite("o@c.example")
    assert caught.value.reason == "unavailable" and caught.value.__cause__ is None
    assert KEY not in repr(caught.value)


# --- where the key may live ----------------------------------------------------------------------


def test_the_key_never_shows_in_the_settings_text() -> None:
    settings = Settings(
        _env_file=None, supabase_url="https://p.supabase.co", supabase_service_role_key=KEY
    )
    assert KEY not in repr(settings) + str(settings.model_dump())
    assert (
        Settings(_env_file=None, supabase_service_role_key="  ").supabase_service_role_key is None
    )


def test_only_the_invite_module_reads_the_key_and_the_browser_and_worker_never_get_it() -> None:
    readers = [
        p.relative_to(ROOT).as_posix()
        for p in (ROOT / "backend" / "app").rglob("*.py")
        if "supabase_service_role_key" in p.read_text(encoding="utf-8")
    ]
    assert sorted(readers) == [
        "backend/app/core/config.py",
        "backend/app/production_app.py",
    ]  # the module that SENDS it receives it as an argument
    web = "\n".join(
        p.read_text(encoding="utf-8", errors="ignore")
        for p in (ROOT / "frontend" / "src").rglob("*")
        if p.is_file()
    )
    assert "SERVICE_ROLE" not in web.upper().replace("-", "_")
    blueprint = (ROOT / "render.yaml").read_text(encoding="utf-8")
    worker = blueprint.split("nexoro-staging-worker")[1].split("nexoro-staging-web")[0]
    group = blueprint.split("services:")[0]
    assert "SUPABASE_SERVICE_ROLE_KEY" not in worker + group


def test_a_new_style_secret_key_goes_in_the_apikey_header_alone_and_a_legacy_jwt_key_in_both() -> (
    None
):
    new_style = "sb_secret_synthetic0123456789"
    assert key_headers(new_style) == {
        "apikey": new_style
    }  # not a JWT: no bearer, or it is parsed and rejected
    legacy = "eyJsynthetic.legacy.jwt"
    assert key_headers(legacy) == {"apikey": legacy, "Authorization": f"Bearer {legacy}"}
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": str(uuid4())})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    SupabaseInviter("https://p.supabase.co/", SecretStr(new_style), None, client).invite(
        "o@c.example"
    )
    assert "authorization" not in seen[0].headers and seen[0].headers["apikey"] == new_style
