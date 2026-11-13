"""authenticate() and the Bearer header parser (AUTH-C1..C3, AUTH-T1, AUTH-T3 forged claims)."""

import inspect
import logging
import traceback
from uuid import UUID

import pytest

from app.core.security import authentication, redaction
from app.core.security import claims as claims_module
from app.core.security.authentication import authenticate, bearer_token_from_header
from app.core.security.claims import ClaimsTokenVerifier, validate_claims
from app.core.security.contracts import (
    ERROR_RESPONSES,
    AuthenticatedUser,
    AuthenticationError,
    AuthFailure,
    UserRecord,
)
from tests.auth_support import (
    NOW,
    OTHER_USER_ID,
    USER_ID,
    FakeSource,
    FakeUsers,
    FakeVerifier,
    active_user,
    claims,
    fake_jwt,
    fixed_clock,
    policy,
)


def _category(token: str | None, verifier: FakeVerifier, users: FakeUsers) -> AuthFailure:
    with pytest.raises(AuthenticationError) as info:
        authenticate(token, verifier, users)
    return info.value.category


# ------------------------------------------------------------------ success


def test_active_user_is_authenticated() -> None:
    result = authenticate(fake_jwt(), FakeVerifier(), FakeUsers(active_user()))

    assert result == AuthenticatedUser(user_id=USER_ID, is_platform_admin=False)


@pytest.mark.parametrize("admin", [True, False])
def test_platform_admin_flag_comes_only_from_the_directory(admin: bool) -> None:
    result = authenticate(fake_jwt(), FakeVerifier(), FakeUsers(active_user(admin=admin)))

    assert result.is_platform_admin is admin


# ------------------------------------------------------------------ missing / failed tokens


@pytest.mark.parametrize("token", [None, "", "   ", "\t\n"])
def test_missing_token_is_rejected_without_calling_anything(token: str | None) -> None:
    verifier, users = FakeVerifier(), FakeUsers(active_user())

    assert _category(token, verifier, users) is AuthFailure.MISSING
    assert verifier.calls == 0
    assert users.lookups == []


@pytest.mark.parametrize("failure", [f for f in AuthFailure if f is not AuthFailure.USER_INVALID])
def test_every_token_failure_passes_through_and_the_directory_is_not_asked(
    failure: AuthFailure,
) -> None:
    users = FakeUsers(active_user())

    assert _category(fake_jwt(), FakeVerifier(failure=failure), users) is failure
    assert users.lookups == []


# ------------------------------------------------------------------ users


def test_unknown_user_is_rejected() -> None:
    assert _category(fake_jwt(), FakeVerifier(), FakeUsers()) is AuthFailure.USER_INVALID


def test_user_known_only_under_another_id_is_rejected() -> None:
    users = FakeUsers(active_user(OTHER_USER_ID))

    assert _category(fake_jwt(), FakeVerifier(), users) is AuthFailure.USER_INVALID


def test_inactive_user_is_rejected_even_if_the_directory_returns_the_record() -> None:
    inactive = UserRecord(user_id=USER_ID, is_active=False, is_platform_admin=True)

    assert _category(fake_jwt(), FakeVerifier(), FakeUsers(inactive)) is AuthFailure.USER_INVALID


def test_directory_answering_for_a_different_user_is_rejected() -> None:
    class Confused:
        def get_active(self, user_id: UUID) -> UserRecord | None:
            return active_user(OTHER_USER_ID, admin=True)

    with pytest.raises(AuthenticationError) as info:
        authenticate(fake_jwt(), FakeVerifier(), Confused())

    assert info.value.category is AuthFailure.USER_INVALID


def test_the_directory_is_asked_on_every_request() -> None:
    users = FakeUsers(active_user())

    authenticate(fake_jwt(), FakeVerifier(), users)
    authenticate(fake_jwt(), FakeVerifier(), users)

    assert users.lookups == [USER_ID, USER_ID]


def test_removal_takes_effect_on_the_next_request() -> None:
    users = FakeUsers(active_user())
    verifier = FakeVerifier()
    assert authenticate(fake_jwt(), verifier, users).user_id == USER_ID

    users.records.clear()

    assert _category(fake_jwt(), verifier, users) is AuthFailure.USER_INVALID


def test_directory_outages_are_not_disguised_as_401() -> None:
    class Down:
        def get_active(self, user_id: UUID) -> UserRecord | None:
            raise ConnectionError("database unavailable")

    with pytest.raises(ConnectionError):
        authenticate(fake_jwt(), FakeVerifier(), Down())


# ------------------------------------------------------------------ AUTH-C3 / AUTH-T3 end to end

_FORGED = {
    "role": "service_role",
    "email": "owner@example.test",
    "is_platform_admin": True,
    "user_metadata": {"is_platform_admin": True, "role": "admin"},
    "app_metadata": {"role": "admin", "is_platform_admin": True},
}


def _pipeline(raw_claims: dict[str, object], users: FakeUsers) -> AuthenticatedUser:
    verifier = ClaimsTokenVerifier(FakeSource(raw_claims), policy(), fixed_clock())
    return authenticate(fake_jwt(), verifier, users)


def test_forged_admin_claims_do_not_make_a_user_an_admin() -> None:
    result = _pipeline({**claims(), **_FORGED}, FakeUsers(active_user(admin=False)))

    assert result == AuthenticatedUser(user_id=USER_ID, is_platform_admin=False)


def test_a_database_admin_stays_admin_whatever_the_token_says() -> None:
    forged_down = {**claims(), "is_platform_admin": False, "role": "authenticated"}

    assert _pipeline(forged_down, FakeUsers(active_user(admin=True))).is_platform_admin is True


def test_forged_email_cannot_pick_the_user() -> None:
    other = active_user(OTHER_USER_ID, admin=True)
    forged = {**claims(), "email": "admin@example.test", "user_id": str(OTHER_USER_ID)}

    result = _pipeline(forged, FakeUsers(active_user(), other))

    assert result.user_id == USER_ID and result.is_platform_admin is False


def test_only_the_verified_subject_is_looked_up() -> None:
    users = FakeUsers(active_user())

    _pipeline({**claims(), **_FORGED}, users)

    assert users.lookups == [USER_ID]


def test_expired_token_never_reaches_the_directory() -> None:
    users = FakeUsers(active_user())
    verifier = ClaimsTokenVerifier(FakeSource(claims(exp=1)), policy(), fixed_clock(NOW))

    with pytest.raises(AuthenticationError) as info:
        authenticate(fake_jwt(), verifier, users)

    assert info.value.category is AuthFailure.EXPIRED
    assert users.lookups == []


# ------------------------------------------------------------------ the client sees one result


def test_every_failure_is_the_same_exception_text_and_the_same_401_body() -> None:
    texts = set()
    for category in AuthFailure:
        error = AuthenticationError(category)
        texts.add((str(error), error.args, type(error)))

    assert len(texts) == 1
    response = ERROR_RESPONSES[AuthenticationError]
    assert (response.status_code, response.detail) == (401, "Not authenticated")
    assert dict(response.headers) == {"WWW-Authenticate": "Bearer"}


def test_real_failures_from_every_stage_are_indistinguishable_to_the_client() -> None:
    users = FakeUsers(active_user())
    attempts: list[tuple[str | None, ClaimsTokenVerifier]] = [
        (None, ClaimsTokenVerifier(FakeSource(claims()), policy(), fixed_clock())),
        (fake_jwt(), ClaimsTokenVerifier(FakeSource(claims(exp=1)), policy(), fixed_clock())),
        (fake_jwt(), ClaimsTokenVerifier(FakeSource(claims(iss="x")), policy(), fixed_clock())),
        (fake_jwt(), ClaimsTokenVerifier(FakeSource(claims(aud="x")), policy(), fixed_clock())),
        (fake_jwt(), ClaimsTokenVerifier(FakeSource(claims(sub="x")), policy(), fixed_clock())),
        (fake_jwt(), ClaimsTokenVerifier(FakeSource(claims(nbf=2**33)), policy(), fixed_clock())),
        (fake_jwt(), ClaimsTokenVerifier(FakeSource(error=ValueError()), policy(), fixed_clock())),
    ]
    seen = set()
    for token, verifier in attempts:
        with pytest.raises(AuthenticationError) as info:
            authenticate(token, verifier, users)
        response = ERROR_RESPONSES[type(info.value)]
        seen.add((str(info.value), response.status_code, response.detail, tuple(response.headers)))

    assert len(seen) == 1


# ------------------------------------------------------------------ no leaks


@pytest.mark.parametrize(
    "failure_claims",
    [claims(exp=1), claims(iss="x"), claims(aud="x"), claims(sub="x"), claims(nbf=2**33)],
)
def test_the_token_never_appears_in_errors_reprs_or_logs(
    failure_claims: dict[str, object], caplog: pytest.LogCaptureFixture
) -> None:
    raw = fake_jwt()
    verifier = ClaimsTokenVerifier(FakeSource(failure_claims), policy(), fixed_clock())
    caplog.set_level(logging.DEBUG)

    with pytest.raises(AuthenticationError) as info:
        authenticate(raw, verifier, FakeUsers(active_user()))

    text = "".join(traceback.format_exception(info.value)) + repr(info.value) + caplog.text
    assert raw not in text
    assert raw.split(".")[1] not in text and raw.split(".")[2] not in text


def test_results_and_policy_reprs_hold_no_token() -> None:
    raw = fake_jwt()
    verifier = ClaimsTokenVerifier(FakeSource(claims()), policy(), fixed_clock())
    user = authenticate(raw, verifier, FakeUsers(active_user()))
    verified = validate_claims(claims(), policy(), NOW)

    for obj in (user, verified, policy()):
        assert raw not in repr(obj)
    assert "role" not in repr(user).lower()


# ------------------------------------------------------------------ Bearer header


def test_bearer_header_yields_the_token() -> None:
    assert bearer_token_from_header("Bearer abc.def.ghi") == "abc.def.ghi"
    assert bearer_token_from_header("bearer abc") == "abc"
    assert bearer_token_from_header("BEARER abc") == "abc"


@pytest.mark.parametrize("header", [None, "", "   ", "Bearer", "bearer"])
def test_missing_header_is_missing(header: str | None) -> None:
    with pytest.raises(AuthenticationError) as info:
        bearer_token_from_header(header)

    assert info.value.category is AuthFailure.MISSING


@pytest.mark.parametrize(
    "header",
    [
        "Basic dXNlcjpwYXNz",
        "Token abc",
        "abc.def.ghi",
        "Bearer  abc",
        "Bearer abc ",
        " Bearer abc",
        "Bearer abc def",
        "Bearer abc\tdef",
        "Bearer\tabc",
        "Bearer abc\n",
        "Bearer: abc",
    ],
)
def test_malformed_header_is_malformed(header: str) -> None:
    with pytest.raises(AuthenticationError) as info:
        bearer_token_from_header(header)

    assert info.value.category is AuthFailure.MALFORMED
    assert header.strip() not in str(info.value)


# ------------------------------------------------------------------ rules for every module


@pytest.mark.parametrize(
    "function",
    [
        authenticate,
        bearer_token_from_header,
        validate_claims,
        ClaimsTokenVerifier.verify,
        redaction.install_redaction,
        redaction.redact_text,
    ],
)
def test_everything_is_synchronous(function: object) -> None:
    assert not inspect.iscoroutinefunction(function)
    assert not inspect.isasyncgenfunction(function)


@pytest.mark.parametrize("module", [authentication, claims_module, redaction])
def test_security_modules_do_not_touch_the_database_or_the_environment(module: object) -> None:
    source = inspect.getsource(module)  # type: ignore[arg-type]

    for forbidden in ("app.db", "sqlalchemy", "os.environ", "getenv", "async def", "await "):
        assert forbidden not in source
