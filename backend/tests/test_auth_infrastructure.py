"""401 versus 503 through the real app: bad credentials are 401, a broken key source or database
is a generic 503 (``Retry-After``, ``no-store``, no ``WWW-Authenticate``); nothing leaks either way.

The chain is the production one (real ``JwtSignatureVerifier`` on generated keys); only the key
source, the user directory and the membership directory are scripted fakes.
"""

import logging
from collections.abc import Callable, Iterator
from uuid import UUID

import psycopg
import pytest
import sqlalchemy.exc
from httpx import Response

from app.api import deps
from app.api.auth_errors import RETRY_AFTER_SECONDS, UNAVAILABLE_DETAIL
from app.core.security.claims import ClaimsTokenVerifier
from app.core.security.contracts import ERROR_RESPONSES, UserRecord
from app.core.security.infrastructure import (
    DATABASE_OUTAGE_ERRORS,
    InfrastructureReason,
    InfrastructureUnavailableError,
)
from app.core.security.jwks import SigningKeyStore
from app.core.security.signature import JwtSignatureVerifier
from tests.auth_support import LEAK_MARKER, claims, fixed_clock, policy
from tests.jwt_support import Clock, ScriptedSource, ec_key, jwk_ec, jwks, sign, unreachable
from tests.rbac_support import ADMIN_ID, TENANT_A, USER_ID, World, build_world

KID = "ec-key-1"
ME = "/api/v1/me"
TENANT_ME = f"/api/v1/client/tenants/{TENANT_A}/me"
ADMIN_ME = "/api/v1/admin/me"
ROUTES = [ME, TENANT_ME, ADMIN_ME]
SERVICE_UNAVAILABLE = {"detail": UNAVAILABLE_DETAIL}


class Rig:
    def __init__(self, source: ScriptedSource) -> None:
        self.world: World = build_world()
        self.source = source
        self.clock = Clock()
        store = SigningKeyStore(source, ("ES256",), monotonic=self.clock)
        self.verifier = ClaimsTokenVerifier(
            JwtSignatureVerifier(store, ("ES256",)), policy(), fixed_clock()
        )
        self.world.app.dependency_overrides[deps.get_token_verifier] = lambda: self.verifier

    def token(self, subject: UUID = USER_ID, **overrides: object) -> str:
        return sign(claims(sub=str(subject), **overrides), ec_key("a"), "ES256", KID)

    def get(self, path: str, token: str | None) -> Response:
        headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
        response: Response = self.world.client.get(path, headers=headers)
        return response

    def path_token(self, path: str, **overrides: object) -> str:
        return self.token(ADMIN_ID if path == ADMIN_ME else USER_ID, **{"aal": "aal2", **overrides})


def good_keys() -> bytes:
    return jwks(jwk_ec(ec_key("a"), KID))


@pytest.fixture(autouse=True)
def _auth_logger_enabled() -> Iterator[None]:
    """Other tests import ``alembic/env.py``, whose ``fileConfig`` (default
    ``disable_existing_loggers=True``) silences every logger that already exists. That is a test
    process artefact (the API process never runs it), but these tests assert on this logger."""
    logger = logging.getLogger("nexoro.auth")
    was_disabled, was_propagating = logger.disabled, logger.propagate
    logger.disabled, logger.propagate = False, True
    yield
    logger.disabled, logger.propagate = was_disabled, was_propagating


@pytest.fixture
def rig() -> Rig:
    return Rig(ScriptedSource(good_keys()))


def assert_503(response: Response) -> None:
    assert response.status_code == 503
    assert response.json() == SERVICE_UNAVAILABLE
    assert response.headers["retry-after"] == RETRY_AFTER_SECONDS
    assert response.headers["cache-control"] == "no-store"
    assert "www-authenticate" not in response.headers  # this is not an authentication failure


def assert_401(response: Response) -> None:
    assert response.status_code == 401
    assert response.json() == {"detail": "Not authenticated"}
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.headers["cache-control"] == "no-store"
    assert "retry-after" not in response.headers


# ------------------------------------------------------------------ real signatures reach RBAC


@pytest.mark.parametrize("path", ROUTES)
def test_a_validly_signed_token_reaches_every_route(rig: Rig, path: str) -> None:
    assert rig.get(path, rig.path_token(path)).status_code == 200


# ------------------------------------------------------------------ bad credentials stay 401


@pytest.mark.parametrize("path", ROUTES)
def test_bad_credentials_are_401_with_the_frozen_contract(rig: Rig, path: str) -> None:
    other = sign(claims(), ec_key("attacker"), "ES256", KID)
    bad_tokens = [
        None,
        "garbage",
        other,  # wrong signature
        rig.path_token(path, exp=1, iat=0),  # expired
        rig.path_token(path, iss="https://evil.example.test/auth/v1"),
        rig.path_token(path, aud="anon"),
        sign(claims(), ec_key("a"), "ES256", "no-such-key"),  # unknown kid
    ]
    for token in bad_tokens:
        assert_401(rig.get(path, token))


# ------------------------------------------------------------------ key-source outage is 503


@pytest.mark.parametrize("path", ROUTES)
@pytest.mark.parametrize(
    "failure", [unreachable(), b"not json", b'{"keys": []}', b'{"keys": [{"kty": "oct"}]}']
)
def test_an_unusable_key_source_is_a_generic_503_on_every_route(
    path: str, failure: bytes | BaseException
) -> None:
    rig = Rig(ScriptedSource(failure))
    assert_503(rig.get(path, rig.path_token(path)))


def test_tokens_that_need_no_key_are_still_401_during_an_outage() -> None:
    rig = Rig(ScriptedSource(unreachable()))
    from tests.jwt_support import forge_hs256, unsigned

    for token in (None, "garbage", unsigned(claims(), KID), forge_hs256(claims(), KID, b"x")):
        assert_401(rig.get(ME, token))
    assert rig.source.fetches == 0  # and none of them made us fetch anything


def test_the_outage_is_not_hammered_and_recovery_is_automatic() -> None:
    source = ScriptedSource(unreachable(), good_keys())
    rig = Rig(source)
    token = rig.token()
    for _ in range(5):
        assert_503(rig.get(ME, token))
        rig.clock.advance(1)
    assert source.fetches == 1  # five requests during the outage, one fetch
    rig.clock.advance(60)
    assert rig.get(ME, token).status_code == 200
    assert source.fetches == 2


def test_cached_keys_keep_working_through_a_short_outage_and_expiry_is_still_401() -> None:
    source = ScriptedSource(good_keys(), unreachable())
    rig = Rig(source)
    assert rig.get(ME, rig.token()).status_code == 200  # loads the keys
    rig.clock.advance(120)
    assert rig.get(ME, rig.token()).status_code == 200  # served from the cache, no fetch
    assert_401(rig.get(ME, rig.token(exp=1, iat=0)))  # a bad token is still a 401, not a 503
    assert source.fetches == 1


def test_a_random_key_id_during_an_outage_is_the_only_way_to_a_503_for_a_bad_token() -> None:
    source = ScriptedSource(good_keys(), unreachable())
    rig = Rig(source)
    rig.get(ME, rig.token())
    rig.clock.advance(61)  # cache fresh, cooldown over: an unknown kid now tries a refresh
    unknown = sign(claims(), ec_key("a"), "ES256", "random-kid")
    assert_503(rig.get(ME, unknown))
    assert rig.get(ME, rig.token()).status_code == 200  # known keys still work


# ------------------------------------------------------------------ database outage is 503


class DownUsers:
    def __init__(self, error: BaseException) -> None:
        self.error = error

    def get_active(self, user_id: UUID) -> UserRecord | None:
        raise self.error


class DownMemberships:
    def __init__(self, error: BaseException) -> None:
        self.error = error

    def resolve(self, user_id: UUID, tenant_id: UUID) -> None:
        raise self.error

    def list_active(self, user_id: UUID) -> list[object]:
        raise self.error


OUTAGES: list[Callable[[], BaseException]] = [
    lambda: InfrastructureUnavailableError(InfrastructureReason.DIRECTORY),
    lambda: psycopg.OperationalError(f"connection to host failed {LEAK_MARKER}"),
    lambda: psycopg.InterfaceError(LEAK_MARKER),
    lambda: sqlalchemy.exc.OperationalError("SELECT 1", {"p": LEAK_MARKER}, Exception(LEAK_MARKER)),
    lambda: sqlalchemy.exc.TimeoutError(LEAK_MARKER),
]


@pytest.mark.parametrize("make", OUTAGES)
@pytest.mark.parametrize("path", ROUTES)
def test_a_user_directory_outage_is_a_503(
    rig: Rig, path: str, make: Callable[[], BaseException]
) -> None:
    rig.world.app.dependency_overrides[deps.get_user_directory] = lambda: DownUsers(make())
    assert_503(rig.get(path, rig.path_token(path)))


@pytest.mark.parametrize("make", OUTAGES)
@pytest.mark.parametrize("path", [ME, TENANT_ME])
def test_a_membership_directory_outage_is_a_503(
    rig: Rig, path: str, make: Callable[[], BaseException]
) -> None:
    rig.world.app.dependency_overrides[deps.get_membership_directory] = lambda: DownMemberships(
        make()
    )
    assert_503(rig.get(path, rig.token()))


def test_a_missing_user_is_still_401_not_503(rig: Rig) -> None:
    ghost = UUID("00000000-0000-4000-8000-0000000000ee")
    assert_401(rig.get(ME, rig.token(ghost)))


def test_other_database_errors_are_bugs_not_outages() -> None:
    mapped = {t for t in DATABASE_OUTAGE_ERRORS}
    for not_an_outage in (
        psycopg.errors.UniqueViolation,
        psycopg.errors.InsufficientPrivilege,
        psycopg.errors.SyntaxError,
        sqlalchemy.exc.IntegrityError,
        sqlalchemy.exc.ProgrammingError,
    ):
        assert not any(issubclass(not_an_outage, t) for t in mapped), not_an_outage


def test_an_unrelated_exception_is_a_500_not_a_503(rig: Rig) -> None:
    from fastapi.testclient import TestClient

    rig.world.app.dependency_overrides[deps.get_user_directory] = lambda: DownUsers(
        RuntimeError(LEAK_MARKER)
    )
    client = TestClient(rig.world.app, raise_server_exceptions=False)
    response = client.get(ME, headers={"Authorization": f"Bearer {rig.token()}"})
    assert response.status_code == 500
    assert LEAK_MARKER not in response.text


# ------------------------------------------------------------------ nothing leaks


@pytest.mark.parametrize("make", OUTAGES)
def test_503_bodies_headers_and_logs_carry_no_internal_detail(
    rig: Rig, make: Callable[[], BaseException], caplog: pytest.LogCaptureFixture
) -> None:
    rig.world.app.dependency_overrides[deps.get_user_directory] = lambda: DownUsers(make())
    token = rig.token()
    with caplog.at_level(logging.DEBUG):
        response = rig.get(ME, token)
    assert_503(response)
    everything = response.text + str(dict(response.headers)) + caplog.text
    assert LEAK_MARKER not in everything
    assert token not in everything
    assert "SELECT" not in everything and "host" not in everything.lower().replace("headers", "")
    assert any(r.getMessage().startswith("service unavailable (") for r in caplog.records)


def test_a_hostile_key_set_body_is_never_echoed(caplog: pytest.LogCaptureFixture) -> None:
    rig = Rig(ScriptedSource(f'{{"keys": "{LEAK_MARKER}"}}'.encode()))
    with caplog.at_level(logging.DEBUG):
        response = rig.get(ME, rig.token())
    assert_503(response)
    assert LEAK_MARKER not in response.text + str(dict(response.headers)) + caplog.text
    assert "jwks_invalid" in caplog.text  # the category is logged, the content never is


def test_the_signing_token_is_never_logged_on_success_or_failure(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    good, bad = rig.token(), sign(claims(), ec_key("attacker"), "ES256", KID)
    with caplog.at_level(logging.DEBUG):
        rig.get(ME, good)
        rig.get(ME, bad)
    assert good not in caplog.text and bad not in caplog.text
    assert good.split(".")[2] not in caplog.text and bad.split(".")[2] not in caplog.text


# ------------------------------------------------------------------ the frozen contract


def test_the_frozen_error_table_is_untouched_by_the_503() -> None:
    assert {r.status_code for r in ERROR_RESPONSES.values()} == {401, 403, 404}
    assert len(ERROR_RESPONSES) == 3
