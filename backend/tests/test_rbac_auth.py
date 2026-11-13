"""Authentication (401): bearer parsing, token and user checks, fail-closed defaults, no leaks."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from httpx import Response

from app.core.config import Settings
from app.core.security.contracts import UserRecord
from app.main import create_app
from tests.rbac_support import (
    ADMIN_ID,
    GHOST_ID,
    OTHER_USER_ID,
    TENANT_A,
    USER_ID,
    World,
    build_world,
    forged_claims_token,
)

CONTRACT_DIR = Path(__file__).resolve().parents[2] / "contracts" / "phase2"
ERROR_401 = json.loads((CONTRACT_DIR / "error_401.json").read_text(encoding="utf-8"))

ME = "/api/v1/me"
CLIENT = f"/api/v1/client/tenants/{TENANT_A}/me"
ADMIN = "/api/v1/admin/me"
PROTECTED = [ME, CLIENT, ADMIN]


def assert_is_frozen_401(response: Response) -> None:
    assert response.status_code == 401
    assert response.json() == ERROR_401
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.fixture
def world() -> World:
    return build_world()


@pytest.mark.parametrize("path", PROTECTED)
def test_missing_authorization_header_is_401_on_every_protected_route(
    world: World, path: str
) -> None:
    assert_is_frozen_401(world.client.get(path))
    assert world.verifier.calls == 0  # a missing header never reaches the verifier
    assert world.users.calls == 0


@pytest.mark.parametrize(
    "header",
    [
        "",
        "   ",
        "Bearer",
        "Bearer ",
        "Basic abc",
        "Token abc",
        "abc",
        "Bearer a b",
        "Bearer  a  b",
        b"Bearer tok\xc3\xa9",
        "Bearer to@ken",
        "Bearer " + "a" * 9000,
    ],
)
def test_malformed_authorization_header_is_401(world: World, header: str | bytes) -> None:
    for path in PROTECTED:
        assert_is_frozen_401(world.client.get(path, headers={"Authorization": header}))
    assert world.verifier.calls == 0  # a malformed header never reaches the verifier


def test_duplicate_authorization_headers_are_rejected(world: World) -> None:
    token = world.tokens["owner_a"]
    response = world.client.get(
        ME, headers=[("Authorization", f"Bearer {token}"), ("Authorization", f"Bearer {token}")]
    )
    assert_is_frozen_401(response)
    assert world.verifier.calls == 0


@pytest.mark.parametrize("scheme", ["Bearer", "bearer", "BEARER", "bEaReR"])
def test_bearer_scheme_is_case_insensitive(world: World, scheme: str) -> None:
    token = world.tokens["owner_a"]
    response = world.client.get(ME, headers={"Authorization": f"{scheme} {token}"})
    assert response.status_code == 200


def test_unknown_token_is_401(world: World) -> None:
    assert_is_frozen_401(world.get(ME, "not-a-real-token"))


def test_unknown_user_is_401(world: World) -> None:
    ghost = world.verifier.issue(GHOST_ID)
    assert_is_frozen_401(world.get(ME, ghost))


def test_inactive_user_is_401_on_every_protected_route(world: World) -> None:
    for path in PROTECTED:
        assert_is_frozen_401(world.get(path, world.tokens["inactive"]))


def test_a_directory_returning_an_inactive_record_is_still_refused(world: World) -> None:
    """Defence in depth: the guard does not trust the directory to have filtered."""
    world.users.forced[ADMIN_ID] = UserRecord(
        user_id=ADMIN_ID, is_active=False, is_platform_admin=True
    )
    assert_is_frozen_401(world.get(ADMIN, world.tokens["admin"]))


def test_a_directory_returning_a_different_user_is_refused(world: World) -> None:
    other = UserRecord(user_id=ADMIN_ID, is_active=True, is_platform_admin=True)
    world.users.forced[USER_ID] = other  # answers for the caller with someone else's record
    assert_is_frozen_401(world.get(ME, world.tokens["owner_a"]))
    assert_is_frozen_401(world.get(ADMIN, world.tokens["owner_a"]))


def test_401_body_and_headers_are_identical_for_every_failure_and_route(world: World) -> None:
    responses = [
        world.client.get(ME),
        world.client.get(CLIENT, headers={"Authorization": "Basic abc"}),
        world.get(ADMIN, "not-a-real-token"),
        world.get(CLIENT, world.tokens["inactive"]),
    ]
    assert len({(r.status_code, r.content, r.headers["www-authenticate"]) for r in responses}) == 1


def test_error_responses_never_contain_the_token(world: World) -> None:
    token = "secret-looking-token-value"
    response = world.get(ME, token)
    assert token not in response.text
    assert token not in json.dumps(dict(response.headers))


def test_token_is_not_written_to_the_log(world: World, caplog: pytest.LogCaptureFixture) -> None:
    token = "another-secret-looking-token"
    with caplog.at_level("DEBUG"):
        world.get(ME, token)
    assert token not in caplog.text


def test_forged_claims_in_a_token_grant_nothing(world: World) -> None:
    """The fake verifier knows no such token, and nothing reads claims anyway."""
    token = forged_claims_token()
    for path in PROTECTED:
        assert_is_frozen_401(world.get(path, token))


def test_user_metadata_admin_claim_cannot_make_a_user_an_admin(world: World) -> None:
    """The verifier vouches for a real non-admin, but the token string carries forged claims."""
    token = forged_claims_token()
    world.verifier.register(token, OTHER_USER_ID)  # a real user who is not an admin
    assert world.get(ADMIN, token).status_code == 403
    assert world.get(ME, token).json()["is_platform_admin"] is False
    assert world.get(CLIENT, token).status_code == 404


def test_authorization_hints_in_other_headers_and_queries_are_ignored(world: World) -> None:
    token = world.tokens["outsider"]
    headers = {
        "Authorization": f"Bearer {token}",
        "X-Is-Platform-Admin": "true",
        "X-Tenant-Id": str(TENANT_A),
        "X-Role": "owner",
    }
    assert world.client.get(f"{ADMIN}?is_platform_admin=true", headers=headers).status_code == 403
    assert world.client.get(f"{CLIENT}?role=owner", headers=headers).status_code == 404


# ---------------------------------------- fail closed when nothing is configured


@pytest.fixture
def unconfigured() -> FastAPI:
    return create_app(Settings(_env_file=None, environment="test"))


@pytest.mark.parametrize("path", PROTECTED)
def test_unconfigured_app_denies_every_protected_route(unconfigured: FastAPI, path: str) -> None:
    client = TestClient(unconfigured)
    assert_is_frozen_401(client.get(path))
    assert_is_frozen_401(client.get(path, headers={"Authorization": "Bearer anything"}))


def test_unconfigured_app_never_grants_access_even_with_a_forged_token(
    unconfigured: FastAPI,
) -> None:
    client = TestClient(unconfigured)
    for path in PROTECTED:
        response = client.get(path, headers={"Authorization": f"Bearer {forged_claims_token()}"})
        assert_is_frozen_401(response)


def test_unconfigured_default_providers_are_closed() -> None:
    from uuid import uuid4

    from app.api import deps
    from app.core.security.contracts import AuditEvent, AuthenticationError

    with pytest.raises(AuthenticationError):
        deps.get_token_verifier().verify("x")
    # DS-1: the directory providers read ``request.app.state.directories``. With none installed
    # (the default) they are the fail-closed ones.
    request = cast(Request, SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace())))
    assert deps.get_user_directory(request).get_active(uuid4()) is None
    assert deps.get_membership_directory(request).resolve(uuid4(), uuid4()) is None
    assert deps.get_membership_directory(request).list_active(uuid4()) == ()
    event = AuditEvent(
        action="x",
        actor_type="system",
        actor_id=None,
        tenant_id=None,
        target_type=None,
        target_id=None,
        request_id=None,
        ip=None,
        metadata={},
    )
    with pytest.raises(RuntimeError):
        deps.get_audit_sink().record(event)


def test_health_stays_public(world: World, unconfigured: FastAPI) -> None:
    for client in (world.client, TestClient(unconfigured)):
        response: Response = client.get("/health")
        assert response.status_code == 200
        assert response.json()["status"] == "ok"


def test_the_first_wave_writes_no_audit_events(world: World) -> None:
    for path in PROTECTED:
        world.get(path, world.tokens["owner_a"])
        world.get(path, world.tokens["admin"])
        world.get(path, None)
    assert world.audit.events == []
