"""Edge cases: other HTTP methods, path variants, odd header forms, request input in errors."""

import pytest

from tests.rbac_support import MISSING_TENANT, TENANT_A, World, build_world

ME = "/api/v1/me"
CLIENT = f"/api/v1/client/tenants/{TENANT_A}/me"
ADMIN = "/api/v1/admin/me"
PROTECTED = [ME, CLIENT, ADMIN]


@pytest.fixture
def world() -> World:
    return build_world()


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
@pytest.mark.parametrize("path", PROTECTED)
def test_other_methods_never_succeed_or_leak_data(world: World, method: str, path: str) -> None:
    for user in ("admin", "owner_a"):
        response = world.client.request(
            method, path, headers={"Authorization": f"Bearer {world.tokens[user]}"}
        )
        assert response.status_code in (401, 403, 404, 405)
        assert b"user_id" not in response.content
    assert world.memberships.resolve_calls == 0  # an unsupported method never reaches a guard


@pytest.mark.parametrize(
    "path",
    [
        "/API/V1/ME",
        "/api/v1/Me",
        "/api/v1/ADMIN/me",
        f"/api/v1/CLIENT/tenants/{TENANT_A}/me",
        "/api/v1//me",
        "/api/v1/admin/me/extra",
        "/api/v1/admin",
        "/api/v1/client",
        f"/api/v1/client/tenants/{TENANT_A}/",
    ],
)
def test_path_variants_never_reach_a_handler_unguarded(world: World, path: str) -> None:
    """A variant either matches no route (404) or, if it matches, is guarded like the original."""
    for user in ("admin", "owner_a"):
        response = world.client.get(path, headers={"Authorization": f"Bearer {world.tokens[user]}"})
        assert response.status_code == 404 or response.status_code in (307, 308)
        assert b"user_id" not in response.content


@pytest.mark.parametrize("path", [ME + "/", ADMIN + "/", CLIENT + "/"])
def test_trailing_slash_redirect_is_still_guarded(world: World, path: str) -> None:
    unauthenticated = world.client.get(path, follow_redirects=True)
    assert unauthenticated.status_code == 401
    member = world.client.get(
        path,
        headers={"Authorization": f"Bearer {world.tokens['outsider']}"},
        follow_redirects=True,
    )
    assert member.status_code in (403, 404, 200)  # 200 only for /me, which any user may read
    assert member.status_code != 200 or path == ME + "/"


@pytest.mark.parametrize(
    "raw",
    ["%2e%2e", "..", "%00", "a%2Fb", "%252e", "-1", "0", "null", "undefined", "'%20OR%201=1"],
)
def test_odd_tenant_path_values_are_plain_404s(world: World, raw: str) -> None:
    response = world.client.get(
        f"/api/v1/client/tenants/{raw}/me",
        headers={"Authorization": f"Bearer {world.tokens['owner_a']}"},
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}
    assert world.memberships.resolve_calls == 0


def test_query_string_input_is_never_echoed_in_errors(world: World) -> None:
    marker = "<script>zzz-marker</script>"
    for path in (ME, ADMIN, CLIENT, f"/api/v1/client/tenants/{MISSING_TENANT}/me"):
        for headers in ({}, {"Authorization": f"Bearer {world.tokens['outsider']}"}):
            response = world.client.get(f"{path}?q={marker}&tenant_id={marker}", headers=headers)
            assert "zzz-marker" not in response.text
            assert "zzz-marker" not in str(dict(response.headers))


def test_unusual_authorization_values_are_not_echoed(world: World) -> None:
    marker = "zzz-header-marker"
    for header in (f"Basic {marker}", f"{marker}", f"Bearer {marker} {marker}", f"Bearer {marker}"):
        response = world.client.get(ME, headers={"Authorization": header})
        assert response.status_code == 401
        assert marker not in response.text
        assert marker not in str(dict(response.headers))


def test_tab_separated_bearer_scheme_is_rejected(world: World) -> None:
    """Integration resolution (was: "accepted once"). Worker B's own parser tolerated a whitespace
    run between scheme and token. The canonical parser (Worker A's, now the only one) accepts
    exactly one space, so a tab-separated header is a 401 before the verifier is asked. This is
    stricter and still the frozen 401; no authorization decision depends on it."""
    token = world.tokens["owner_a"]
    for header in (f"Bearer\t{token}", f"Bearer\t{token}\t{token}"):
        response = world.client.get(ME, headers={"Authorization": header})
        assert response.status_code == 401
        assert response.json() == {"detail": "Not authenticated"}
    assert world.verifier.calls == 0


def test_token_in_query_or_cookie_is_not_accepted(world: World) -> None:
    token = world.tokens["owner_a"]
    assert world.client.get(f"{ME}?access_token={token}").status_code == 401
    assert world.client.get(ME, headers={"Cookie": f"access_token={token}"}).status_code == 401
    assert world.verifier.calls == 0
