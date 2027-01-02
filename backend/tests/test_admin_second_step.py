"""M4 and S10-T03: a platform admin account needs the second sign-in step (``aal2``) everywhere but
/me, and an owner in every workspace they own."""

import pytest

from app.api import deps
from app.core.security.contracts import TenantRole
from tests.rbac_support import TENANT_A, TENANT_B, effective_routes
from tests.test_integration_auth_rbac import (
    ADMIN,
    ADMIN_ME,
    ME,
    USER,
    Chain,
    chain,  # noqa: F401 - fixture
    tenant_me,
)
from tests.test_route_coverage import dependency_calls

REQUIRED = {"detail": "mfa_required"}


@pytest.mark.parametrize("mark", [{}, {"aal": "aal1"}, {"aal": "AAL2"}, {"aal": ["aal2"]}])
def test_an_admin_without_the_second_step_is_asked_for_it(
    chain: Chain,  # noqa: F811
    mark: dict[str, object],
) -> None:
    chain.memberships.add(ADMIN, TENANT_A, TenantRole.OWNER)
    token = chain.token_for(ADMIN, "tok-password-only", **mark)
    for path in (ADMIN_ME, tenant_me(TENANT_A), tenant_me(TENANT_B)):
        reply = chain.get(path, token)
        assert (reply.status_code, reply.json()) == (403, REQUIRED), path
        assert reply.headers["cache-control"] == "no-store"
        assert "www-authenticate" not in reply.headers
    assert chain.get(ME, token).json()["is_platform_admin"] is True  # so the page can ask


def test_an_admin_with_the_second_step_is_let_in(chain: Chain) -> None:  # noqa: F811
    chain.memberships.add(ADMIN, TENANT_A, TenantRole.OWNER)
    token = chain.token_for(ADMIN, "tok-both-steps", aal="aal2")
    assert chain.get(ADMIN_ME, token).status_code == 200
    assert chain.get(tenant_me(TENANT_A), token).status_code == 200
    assert chain.get(tenant_me(TENANT_B), token).status_code == 404


@pytest.mark.parametrize("mark", [{}, {"aal": "aal1"}, {"aal": "aal2"}])
def test_the_step_changes_nothing_for_anyone_else(
    chain: Chain,  # noqa: F811
    mark: dict[str, object],
) -> None:
    token = chain.token_for(USER, "tok-client", **mark)
    for role in (TenantRole.MEMBER, TenantRole.VIEWER):
        chain.memberships.add(USER, TENANT_A, role)
        assert chain.get(tenant_me(TENANT_A), token).status_code == 200
    refused = chain.get(ADMIN_ME, token)  # the second step makes nobody an admin
    assert (refused.status_code, refused.json()) == (403, {"detail": "Forbidden"})


@pytest.mark.parametrize("mark", [{}, {"aal": "aal1"}, {"aal": "AAL2"}, {"aal": ["aal2"]}])
def test_an_owner_without_the_second_step_is_asked_for_it_only_where_they_are_owner(
    chain: Chain,  # noqa: F811
    mark: dict[str, object],
) -> None:
    chain.memberships.add(USER, TENANT_B, TenantRole.MEMBER)
    token = chain.token_for(USER, "tok-password-only", **mark)
    reply = chain.get(tenant_me(TENANT_A), token)
    assert (reply.status_code, reply.json()) == (403, REQUIRED)
    assert chain.get(tenant_me(TENANT_B), token).status_code == 200
    assert chain.get(ME, token).status_code == 200
    chain.memberships.add(USER, TENANT_B, TenantRole.OWNER)  # asked from the very next request on
    assert chain.get(tenant_me(TENANT_B), token).json() == REQUIRED


def test_me_is_the_only_signed_in_route_without_the_check(chain: Chain) -> None:  # noqa: F811
    signed_in = {
        route.path: list(dependency_calls(route.dependant))
        for route in effective_routes(chain.app)
        if route.dependant is not None
    }
    open_routes = {
        path
        for path, calls in signed_in.items()
        if deps.current_user in calls and deps.require_second_step not in calls
    }
    assert open_routes == {ME}
