"""Integration of authentication (Worker A) with RBAC (Worker B), end to end through the real app.

The chain under test is the real one: HTTP header -> canonical parser -> ``ClaimsTokenVerifier``
(claims policy: issuer, audience, expiry) -> ``authenticate`` -> user directory -> RBAC guards.
Only the two outermost edges are faked: the signature check (``FakeClaims``, a stand-in for the
future PyJWT adapter, which is not installed) and the in-memory directories. Nothing here touches
a network or a database.
"""

import io
import logging
import re
from collections.abc import Mapping
from pathlib import Path
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response

from app.api import deps
from app.core.config import Settings
from app.core.security.authentication import bearer_token_from_header
from app.core.security.claims import ClaimsPolicy, ClaimsTokenVerifier
from app.core.security.contracts import AuthenticationError, AuthFailure, TenantRole
from app.core.security.redaction import RedactionFilter, install_redaction
from app.main import create_app
from tests.auth_support import (
    AUDIENCE,
    ISSUER,
    LEAK_MARKER,
    NOW_TS,
    claims,
    fixed_clock,
)
from tests.rbac_support import (
    MISSING_TENANT,
    TENANT_A,
    TENANT_B,
    FakeMembershipDirectory,
    FakeUserDirectory,
    World,
    build_world,
)

USER = UUID("11111111-1111-4111-8111-111111111111")
ADMIN = UUID("33333333-3333-4333-8333-333333333333")
SUSPENDED_USER = UUID("44444444-4444-4444-8444-444444444444")

ME = "/api/v1/me"
ADMIN_ME = "/api/v1/admin/me"


def tenant_me(tenant: object) -> str:
    return f"/api/v1/client/tenants/{tenant}/me"


class FakeClaims:
    """Stands in for the signature check: returns the claims registered for a token string, and
    counts calls. An unknown token is a signature failure (a 401), like a forged one."""

    def __init__(self) -> None:
        self.by_token: dict[str, Mapping[str, object]] = {}
        self.calls = 0

    def verified_claims(self, token: str) -> Mapping[str, object]:
        self.calls += 1
        found = self.by_token.get(token)
        if found is None:
            raise AuthenticationError(AuthFailure.SIGNATURE)
        return found


class Chain:
    def __init__(self) -> None:
        self.source = FakeClaims()
        self.users = FakeUserDirectory()
        self.memberships = FakeMembershipDirectory()
        policy = ClaimsPolicy(issuer=ISSUER, audience=AUDIENCE, leeway_seconds=30)
        self.verifier = ClaimsTokenVerifier(self.source, policy, fixed_clock())
        self.app = create_app(Settings(_env_file=None, environment="test"))
        self.app.dependency_overrides[deps.get_token_verifier] = lambda: self.verifier
        self.app.dependency_overrides[deps.get_user_directory] = lambda: self.users
        self.app.dependency_overrides[deps.get_membership_directory] = lambda: self.memberships
        self.client = TestClient(self.app)

        self.users.add(USER)
        self.users.add(ADMIN, admin=True)
        self.users.add(SUSPENDED_USER, active=False)
        self.memberships.add(USER, TENANT_A, TenantRole.OWNER)
        self.memberships.add(SUSPENDED_USER, TENANT_A, TenantRole.OWNER)
        self.memberships.existing_tenants.update({TENANT_A, TENANT_B})
        self.token_for(USER, "tok-user", aal="aal2")
        self.token_for(ADMIN, "tok-admin", sub=ADMIN, aal="aal2")
        self.token_for(SUSPENDED_USER, "tok-suspended", sub=SUSPENDED_USER)

    def token_for(self, who: UUID, token: str, **overrides: object) -> str:
        sub = overrides.pop("sub", who)
        self.source.by_token[token] = claims(sub=str(sub), **overrides)
        return token

    def get(self, path: str, token: str | None = None, **headers: str) -> Response:
        sent = dict(headers)
        if token is not None:
            sent["Authorization"] = f"Bearer {token}"
        response: Response = self.client.get(path, headers=sent)
        return response


@pytest.fixture
def chain() -> Chain:
    return Chain()


ALL_ROUTES = [ME, ADMIN_ME, tenant_me(TENANT_A)]


# ------------------------------------------------------------------ the chain works end to end


def test_a_valid_token_reaches_every_route_it_is_entitled_to(chain: Chain) -> None:
    assert chain.get(ME, "tok-user").status_code == 200
    assert chain.get(tenant_me(TENANT_A), "tok-user").json()["role"] == "owner"
    assert chain.get(ADMIN_ME, "tok-admin").status_code == 200


# ------------------------------------------------------------------ invalid and expired tokens


@pytest.mark.parametrize("path", ALL_ROUTES)
def test_unknown_token_is_401_everywhere(chain: Chain, path: str) -> None:
    response = chain.get(path, "forged-token")
    assert response.status_code == 401
    assert response.json() == {"detail": "Not authenticated"}
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize("path", ALL_ROUTES)
def test_expired_token_is_401_even_for_a_valid_member(chain: Chain, path: str) -> None:
    chain.token_for(USER, "tok-expired", exp=NOW_TS - 3600, iat=NOW_TS - 7200)
    chain.token_for(ADMIN, "tok-expired-admin", sub=ADMIN, exp=NOW_TS - 3600, iat=NOW_TS - 7200)
    token = "tok-expired-admin" if path == ADMIN_ME else "tok-expired"
    response = chain.get(path, token)
    assert response.status_code == 401
    assert response.json() == {"detail": "Not authenticated"}
    assert chain.users.calls == 0  # rejected before any directory is asked
    assert chain.memberships.resolve_calls == 0


def test_token_not_yet_valid_is_401(chain: Chain) -> None:
    chain.token_for(USER, "tok-future", nbf=NOW_TS + 3600, iat=NOW_TS - 60)
    assert chain.get(ME, "tok-future").status_code == 401


def test_a_token_without_expiry_is_401(chain: Chain) -> None:
    chain.token_for(USER, "tok-no-exp", exp=None)
    assert chain.get(ME, "tok-no-exp").status_code == 401


# ------------------------------------------------------------ issuer and audience stay enforced


@pytest.mark.parametrize(
    "bad",
    [
        {"iss": "https://evil.example.test/auth/v1"},
        {"iss": None},
        {"aud": "someone-else"},
        {"aud": None},
        {"aud": ["other", "another"]},
        {"aud": []},
        {"aud": 7},
    ],
)
@pytest.mark.parametrize("path", ALL_ROUTES)
def test_wrong_issuer_or_audience_is_401(chain: Chain, path: str, bad: dict[str, object]) -> None:
    sub = ADMIN if path == ADMIN_ME else USER
    chain.token_for(sub, "tok-bad", **bad)
    response = chain.get(path, "tok-bad")
    assert response.status_code == 401
    assert response.json() == {"detail": "Not authenticated"}
    assert chain.users.calls == 0


def test_an_audience_list_is_accepted_only_when_it_contains_the_expected_audience(
    chain: Chain,
) -> None:
    """RFC 7519 allows ``aud`` to be a list. Worker A's policy accepts it only when the expected
    audience is a member; the check is not weakened by integration."""
    chain.token_for(USER, "tok-aud-list", aud=[AUDIENCE, "other"])
    assert chain.get(ME, "tok-aud-list").status_code == 200


# ------------------------------------------------------------------ authentication leaks nothing


def test_failures_have_one_fixed_body_whatever_the_reason(chain: Chain) -> None:
    chain.token_for(USER, "tok-expired", exp=NOW_TS - 3600, iat=NOW_TS - 7200)
    chain.token_for(USER, "tok-iss", iss="https://evil.example.test")
    chain.token_for(SUSPENDED_USER, "tok-inactive-user", sub=SUSPENDED_USER)
    chain.token_for(UUID(int=99), "tok-ghost", sub=UUID(int=99))
    answers = set()
    for token in ("nope", "tok-expired", "tok-iss", "tok-inactive-user", "tok-ghost"):
        response = chain.get(ME, token)
        assert response.status_code == 401
        answers.add(
            (
                response.content,
                tuple(sorted((k, v) for k, v in response.headers.items() if k != "date")),
            )
        )
    assert len(answers) == 1


def test_a_token_marker_never_appears_in_any_response(chain: Chain) -> None:
    marker = LEAK_MARKER
    for header in (f"Bearer {marker}", f"Basic {marker}", marker, f"Bearer {marker} {marker}"):
        response = chain.client.get(ME, headers={"Authorization": header})
        assert response.status_code == 401
        assert marker not in response.text
        assert marker not in str(dict(response.headers))


def test_an_unexpected_verifier_error_is_still_a_clean_401(chain: Chain) -> None:
    class Boom:
        def verified_claims(self, token: str) -> Mapping[str, object]:
            raise RuntimeError(f"internal detail {LEAK_MARKER}")

    chain.verifier = ClaimsTokenVerifier(Boom(), ClaimsPolicy(ISSUER, AUDIENCE, 30), fixed_clock())
    response = chain.get(ME, "tok-user")
    assert response.status_code == 401
    assert LEAK_MARKER not in response.text


def test_tokens_never_reach_the_logs_through_the_real_app(chain: Chain) -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(RedactionFilter())
    root = logging.getLogger()
    root.addHandler(handler)
    previous = root.level
    root.setLevel(logging.DEBUG)
    try:
        install_redaction()
        chain.get(ME, "forged-token", **{"X-Debug": LEAK_MARKER})
        logging.getLogger("app.test").error("Authorization: Bearer %s", "tok-user-secret-value")
    finally:
        root.removeHandler(handler)
        root.setLevel(previous)
    text = stream.getvalue()
    assert "tok-user-secret-value" not in text
    assert "forged-token" not in text


# ------------------------------------------------------------------ authorization still holds


def test_a_deactivated_user_with_a_valid_token_is_401(chain: Chain) -> None:
    for path in (ME, tenant_me(TENANT_A)):
        assert chain.get(path, "tok-suspended").status_code == 401


def test_suspended_membership_and_suspended_tenant_are_denied_as_404(chain: Chain) -> None:
    chain.memberships.add(USER, TENANT_B, TenantRole.OWNER, active=False)
    inactive = chain.get(tenant_me(TENANT_B), "tok-user")
    chain.memberships.suspended_tenants.add(TENANT_A)
    suspended = chain.get(tenant_me(TENANT_A), "tok-user")
    assert inactive.status_code == suspended.status_code == 404
    assert inactive.content == suspended.content == b'{"detail":"Not Found"}'


def test_non_member_unknown_and_malformed_tenants_are_indistinguishable(chain: Chain) -> None:
    chain.users.add(UUID(int=7))
    chain.token_for(UUID(int=7), "tok-outsider", sub=UUID(int=7))
    answers = {
        (r.status_code, r.content, r.headers["cache-control"])
        for r in (
            chain.get(tenant_me(TENANT_A), "tok-outsider"),  # exists, not a member
            chain.get(tenant_me(MISSING_TENANT), "tok-user"),  # does not exist
            chain.get(tenant_me("not-a-uuid"), "tok-user"),  # malformed
            chain.get(tenant_me(str(TENANT_A).replace("-", "")), "tok-user"),  # not canonical
        )
    }
    assert answers == {(404, b'{"detail":"Not Found"}', "no-store")}


def test_malformed_tenant_id_is_not_echoed_and_checked_after_authentication(chain: Chain) -> None:
    echo = "bad-tenant-" + LEAK_MARKER
    unauthenticated = chain.get(tenant_me(echo))
    authenticated = chain.get(tenant_me(echo), "tok-user")
    assert unauthenticated.status_code == 401  # 401 first, never 404 or 422
    assert authenticated.status_code == 404
    assert echo not in authenticated.text
    assert chain.get(tenant_me(echo), "forged-token").status_code == 401


def test_a_platform_admin_without_membership_does_not_bypass_tenant_authorization(
    chain: Chain,
) -> None:
    for tenant in (TENANT_A, TENANT_B, MISSING_TENANT):
        response = chain.get(tenant_me(tenant), "tok-admin")
        assert response.status_code == 404
        assert response.json() == {"detail": "Not Found"}


def test_a_regular_user_is_forbidden_from_admin_routes(chain: Chain) -> None:
    response = chain.get(ADMIN_ME, "tok-user")
    assert response.status_code == 403
    assert response.json() == {"detail": "Forbidden"}


def test_claims_in_the_token_cannot_grant_admin_or_membership(chain: Chain) -> None:
    chain.token_for(
        USER,
        "tok-forged-claims",
        role="admin",
        is_platform_admin=True,
        app_metadata={"role": "service_role", "is_platform_admin": True},
        user_metadata={"is_platform_admin": True},
    )
    assert chain.get(ADMIN_ME, "tok-forged-claims").status_code == 403
    assert chain.get(tenant_me(TENANT_B), "tok-forged-claims").status_code == 404
    assert chain.get(ME, "tok-forged-claims").json()["is_platform_admin"] is False


def test_directories_are_asked_on_every_request(chain: Chain) -> None:
    chain.get(tenant_me(TENANT_A), "tok-user")
    chain.get(tenant_me(TENANT_A), "tok-user")
    assert chain.users.calls == 2
    assert chain.memberships.resolve_calls == 2
    chain.memberships.memberships.clear()
    assert chain.get(tenant_me(TENANT_A), "tok-user").status_code == 404  # removal is immediate


# ------------------------------------------------------------------ order of checks and caching


@pytest.mark.parametrize("path", ALL_ROUTES)
def test_unauthenticated_is_401_before_anything_else(chain: Chain, path: str) -> None:
    response = chain.get(path)
    assert response.status_code == 401
    assert chain.users.calls == 0
    assert chain.memberships.resolve_calls == 0


@pytest.mark.parametrize("path", ALL_ROUTES)
@pytest.mark.parametrize("token", [None, "forged-token", "tok-user"])
def test_every_response_including_errors_is_not_cached(
    chain: Chain, path: str, token: str | None
) -> None:
    response = chain.get(path, token)
    assert response.headers["cache-control"] == "no-store"


def test_the_error_responses_are_not_cached_for_404_and_403(chain: Chain) -> None:
    assert chain.get(tenant_me(TENANT_B), "tok-user").headers["cache-control"] == "no-store"
    assert chain.get(ADMIN_ME, "tok-user").headers["cache-control"] == "no-store"


# ------------------------------------------------------------------ one canonical header parser

HEADERS = [
    ("Bearer tok-user", True),
    ("bearer tok-user", True),
    ("BEARER tok-user", True),
    ("Bearer  tok-user", False),  # two spaces
    ("Bearer\ttok-user", False),  # tab
    (" Bearer tok-user", False),
    ("Bearer tok-user ", False),
    ("Bearer tok-user extra", False),
    ("Bearer", False),
    ("Bearer ", False),
    ("Basic tok-user", False),
    ("tok-user", False),
    ("Bearer tok user", False),
    ("Bearer tok$user", False),
    ("Bearer " + "a" * 9000, False),  # longer than MAX_TOKEN_LENGTH (8192)
]


@pytest.mark.parametrize(("header", "accepted"), HEADERS)
def test_header_parity_between_the_http_layer_and_the_canonical_parser(
    chain: Chain, header: str, accepted: bool
) -> None:
    """The dependency adds nothing of its own to the parse: whatever the canonical parser accepts
    reaches the verifier, and everything else is a 401 before the verifier is asked."""
    try:
        bearer_token_from_header(header)
        parsed_ok = True
    except AuthenticationError:
        parsed_ok = False
    assert parsed_ok is accepted
    response = chain.client.get(ME, headers={"Authorization": header})
    if parsed_ok:
        assert response.status_code == 200
    else:
        assert response.status_code == 401
        assert chain.source.calls == 0


def test_duplicate_authorization_headers_are_never_accepted(chain: Chain) -> None:
    response = chain.client.get(
        ME,
        headers=[("Authorization", "Bearer tok-user"), ("Authorization", "Bearer tok-user")],
    )
    assert response.status_code == 401
    assert chain.source.calls == 0


def test_token_in_query_or_cookie_is_not_accepted(chain: Chain) -> None:
    assert chain.client.get(f"{ME}?access_token=tok-user").status_code == 401
    assert chain.client.get(ME, headers={"Cookie": "access_token=tok-user"}).status_code == 401
    assert chain.source.calls == 0


def test_the_dependency_layer_has_no_second_authentication_implementation() -> None:
    """deps.py must delegate: it may not look users up or validate token syntax itself."""
    text = Path(deps.__file__).read_text(encoding="utf-8")
    assert "authenticate(token, verifier, users)" in text
    assert "bearer_token_from_header(" in text
    # The user lookup lives only in ``authenticate`` (deps.py only has the fail-closed stub class).
    assert "users.get_active(" not in text
    assert "re.compile" not in text  # the token pattern lives only in the canonical parser
    assert re.search(r"\.split\(", text) is None


# ------------------------------------------------------------------ fail closed when unconfigured


def test_an_unconfigured_app_denies_everything() -> None:
    client = TestClient(create_app(Settings(_env_file=None, environment="test")))
    for path in ALL_ROUTES:
        response = client.get(path, headers={"Authorization": "Bearer tok-user"})
        assert response.status_code == 401
        assert response.json() == {"detail": "Not authenticated"}


def test_the_existing_rbac_world_still_works_through_the_canonical_chain() -> None:
    world: World = build_world()
    assert world.get(ME, world.tokens["owner_a"]).status_code == 200
    assert world.get(ME).status_code == 401
    assert world.get(ADMIN_ME, world.tokens["owner_a"]).status_code == 403


# ------------------------------------------------- every real client route, from outside the tenant


def _client_calls(app: FastAPI) -> list[tuple[str, str]]:
    """Each client route of the real app, aimed at tenant B with made-up resource ids."""
    found = []
    for template, methods in app.openapi()["paths"].items():
        if template.startswith("/api/v1/client/tenants/{tenant_id}"):
            path = template.replace("{tenant_id}", str(TENANT_B))
            path = re.sub(r"\{[a-z_]+\}", str(SUSPENDED_USER), path)
            found += [(method.upper(), path) for method in methods]
    return found


@pytest.mark.parametrize(("token", "status"), [(None, 401), ("tok-user", 404)])
def test_no_client_route_serves_a_signed_out_caller_or_another_tenant(
    chain: Chain, token: str | None, status: int
) -> None:
    calls = _client_calls(chain.app)
    assert len(calls) > 50
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    refusal = {401: "Not authenticated", 404: "Not Found"}[status]
    wrong = []
    for method, path in calls:
        got = chain.client.request(method, path, headers=headers)
        if got.status_code != status or got.json() != {"detail": refusal}:
            wrong.append((method, path, got.status_code, got.text[:80]))
    assert wrong == []
