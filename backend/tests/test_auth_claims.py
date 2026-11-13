"""Claims validation (AUTH-C1, AUTH-C3, AUTH-T1) for ALREADY signature-verified claims.

No signatures here: tests that need real JWS signatures (alg none, wrong signature, unknown key id,
algorithm confusion) wait for the PyJWT adapter and are listed in the Worker A report.
"""

import dataclasses
import traceback
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.core.security import claims as claims_module
from app.core.security.claims import (
    MAX_TOKEN_LENGTH,
    ClaimsPolicy,
    ClaimsTokenVerifier,
    validate_claims,
)
from app.core.security.contracts import AuthenticationError, AuthFailure, VerifiedToken
from tests.auth_support import (
    AUDIENCE,
    ISSUER,
    LEAK_MARKER,
    LEEWAY,
    NOW,
    NOW_TS,
    USER_ID,
    FakeSource,
    claims,
    fake_jwt,
    fixed_clock,
    policy,
)


def _failure(raw: Mapping[str, object], *, leeway: int = LEEWAY) -> AuthFailure:
    with pytest.raises(AuthenticationError) as info:
        validate_claims(raw, policy(leeway), NOW)
    return info.value.category


# ------------------------------------------------------------------ the happy path


def test_valid_claims_build_a_verified_token() -> None:
    token = validate_claims(claims(aal="aal2"), policy(), NOW)

    assert token == VerifiedToken(
        subject=USER_ID,
        issuer=ISSUER,
        audience=AUDIENCE,
        issued_at=datetime.fromtimestamp(NOW_TS - 60, tz=UTC),
        expires_at=datetime.fromtimestamp(NOW_TS + 3600, tz=UTC),
        assurance_level="aal2",
    )
    assert token.issued_at.tzinfo is not None and token.expires_at.tzinfo is not None


def test_fractional_timestamps_are_accepted() -> None:
    token = validate_claims(claims(exp=NOW_TS + 100.5, iat=NOW_TS - 0.25), policy(), NOW)

    assert token.expires_at == datetime.fromtimestamp(NOW_TS + 100.5, tz=UTC)


def test_uppercase_subject_gives_the_same_uuid() -> None:
    token = validate_claims(claims(sub=str(USER_ID).upper()), policy(), NOW)

    assert token.subject == USER_ID


def test_audience_may_be_a_list_that_contains_the_expected_value() -> None:
    token = validate_claims(claims(aud=["other", AUDIENCE]), policy(), NOW)

    assert token.audience == AUDIENCE


# ------------------------------------------------------------------ issuer


@pytest.mark.parametrize(
    "issuer",
    [
        "https://evil.example.test/auth/v1",
        ISSUER + "/",
        ISSUER + "/extra",
        ISSUER[:-1],
        ISSUER.upper(),
        "",
        None,
        123,
        ["x", ISSUER],
    ],
)
def test_wrong_or_missing_issuer_is_rejected(issuer: object) -> None:
    assert _failure(claims(iss=issuer)) is AuthFailure.ISSUER


# ------------------------------------------------------------------ audience


@pytest.mark.parametrize(
    "audience",
    ["anon", "", "Authenticated", None, [], ["anon", "other"], [AUDIENCE, 5], 7, {"a": AUDIENCE}],
)
def test_wrong_or_missing_audience_is_rejected(audience: object) -> None:
    assert _failure(claims(aud=audience)) is AuthFailure.AUDIENCE


# ------------------------------------------------------------------ subject


@pytest.mark.parametrize(
    "subject",
    [
        None,
        "",
        "not-a-uuid",
        str(USER_ID).replace("-", ""),
        "{" + str(USER_ID) + "}",
        "urn:uuid:" + str(USER_ID),
        " " + str(USER_ID),
        str(USER_ID) + "\n",
        str(USER_ID)[:-1],
        str(USER_ID) + "0",
        12345,
        [str(USER_ID)],
        USER_ID,  # a real UUID object is not what a JWT carries; only the string form counts
    ],
)
def test_bad_subject_is_rejected_as_malformed(subject: object) -> None:
    assert _failure(claims(sub=subject)) is AuthFailure.MALFORMED


# ------------------------------------------------------------------ iat / exp / nbf shape


@pytest.mark.parametrize("name", ["iat", "exp"])
@pytest.mark.parametrize(
    "value",
    [None, "1700000000", True, False, [], float("nan"), float("inf"), -1, 10**15, 10**30],
)
def test_required_timestamps_must_be_sane_numbers(name: str, value: object) -> None:
    assert _failure(claims(**{name: value})) is AuthFailure.MALFORMED


@pytest.mark.parametrize("value", ["1700000000", True, float("nan"), -5, 10**15])
def test_optional_not_before_must_be_a_sane_number_when_present(value: object) -> None:
    assert _failure(claims(nbf=value)) is AuthFailure.MALFORMED


def test_claims_that_are_not_a_mapping_are_malformed() -> None:
    with pytest.raises(AuthenticationError) as info:
        validate_claims(["not", "a", "mapping"], policy(), NOW)  # type: ignore[arg-type]
    assert info.value.category is AuthFailure.MALFORMED


# ------------------------------------------------------------------ expiry and leeway


def test_expired_token_is_rejected() -> None:
    assert _failure(claims(exp=NOW_TS - 3600)) is AuthFailure.EXPIRED


def test_expiry_leeway_boundary_with_default_leeway() -> None:
    # now >= exp + leeway is expired; one second less is still valid.
    still_valid = claims(exp=NOW_TS - LEEWAY + 1)
    assert validate_claims(still_valid, policy(), NOW).expires_at < NOW
    assert _failure(claims(exp=NOW_TS - LEEWAY)) is AuthFailure.EXPIRED


def test_zero_leeway_means_no_tolerance() -> None:
    assert validate_claims(claims(exp=NOW_TS + 1), policy(0), NOW).subject == USER_ID
    assert _failure(claims(exp=NOW_TS), leeway=0) is AuthFailure.EXPIRED
    assert _failure(claims(exp=NOW_TS - 1), leeway=0) is AuthFailure.EXPIRED


def test_maximum_leeway_is_sixty_seconds() -> None:
    assert validate_claims(claims(exp=NOW_TS - 59), policy(60), NOW).subject == USER_ID
    assert _failure(claims(exp=NOW_TS - 60), leeway=60) is AuthFailure.EXPIRED


# ------------------------------------------------------------------ not before / issued in future


def test_not_yet_valid_token_is_rejected() -> None:
    assert _failure(claims(nbf=NOW_TS + 3600)) is AuthFailure.NOT_YET_VALID


def test_not_before_leeway_boundary() -> None:
    assert validate_claims(claims(nbf=NOW_TS + LEEWAY), policy(), NOW).subject == USER_ID
    assert _failure(claims(nbf=NOW_TS + LEEWAY + 1)) is AuthFailure.NOT_YET_VALID


def test_not_before_in_the_past_is_fine() -> None:
    assert validate_claims(claims(nbf=NOW_TS - 10), policy(), NOW).subject == USER_ID


def test_token_issued_in_the_future_is_rejected() -> None:
    assert _failure(claims(iat=NOW_TS + 3600, exp=NOW_TS + 7200)) is AuthFailure.NOT_YET_VALID


def test_issued_at_leeway_boundary() -> None:
    ok = claims(iat=NOW_TS + LEEWAY)
    assert validate_claims(ok, policy(), NOW).subject == USER_ID
    assert _failure(claims(iat=NOW_TS + LEEWAY + 1)) is AuthFailure.NOT_YET_VALID


# ------------------------------------------------------------------ order of checks


def test_checks_run_in_a_fixed_order_so_the_category_is_deterministic() -> None:
    everything_wrong = claims(iss="x", aud="y", sub="z", exp=NOW_TS - 9999)
    assert _failure(everything_wrong) is AuthFailure.ISSUER
    assert _failure({**everything_wrong, "iss": ISSUER}) is AuthFailure.AUDIENCE
    assert _failure({**everything_wrong, "iss": ISSUER, "aud": AUDIENCE}) is AuthFailure.MALFORMED
    expired_and_early = claims(exp=NOW_TS - 9999, nbf=NOW_TS + 9999)
    assert _failure(expired_and_early) is AuthFailure.EXPIRED


# ------------------------------------------------------------------ AUTH-C3: claims decide nothing


FORGED = {
    "role": "service_role",
    "email": "admin@example.test",
    "is_platform_admin": True,
    "platform_admin": True,
    "app_metadata": {"role": "admin", "is_platform_admin": True, "tenant_id": str(USER_ID)},
    "user_metadata": {"role": "owner", "is_platform_admin": True, "tenant_ids": [str(USER_ID)]},
    "memberships": [{"tenant_id": str(USER_ID), "role": "owner"}],
    "permissions": ["tenant.read", "*"],
}


def test_forged_authorization_claims_have_no_effect_at_all() -> None:
    plain = validate_claims(claims(), policy(), NOW)
    forged = validate_claims({**claims(), **FORGED}, policy(), NOW)

    assert forged == plain


def test_a_verified_token_has_no_place_to_carry_authorization_data() -> None:
    names = {f.name for f in dataclasses.fields(VerifiedToken)}

    assert names == {"subject", "issuer", "audience", "issued_at", "expires_at", "assurance_level"}


def test_the_validator_reads_only_the_documented_claims() -> None:
    source = Path(claims_module.__file__).read_text(encoding="utf-8")

    for forbidden in ("role", "email", "user_metadata", "app_metadata", "is_platform_admin"):
        assert f'"{forbidden}"' not in source


@pytest.mark.parametrize("assurance", [None, 2, "", "x" * 33, ["aal2"]])
def test_unusable_assurance_level_becomes_none(assurance: object) -> None:
    token = validate_claims(claims(aal=assurance), policy(), NOW)

    assert token.assurance_level is None


# ------------------------------------------------------------------ the policy


@pytest.mark.parametrize("leeway", [-1, 61, 1000])
def test_leeway_above_sixty_seconds_or_negative_is_refused(leeway: int) -> None:
    with pytest.raises(ValueError, match="leeway"):
        ClaimsPolicy(issuer=ISSUER, audience=AUDIENCE, leeway_seconds=leeway)


def test_boolean_leeway_is_refused() -> None:
    with pytest.raises(ValueError, match="leeway"):
        ClaimsPolicy(issuer=ISSUER, audience=AUDIENCE, leeway_seconds=True)


@pytest.mark.parametrize(("issuer", "audience"), [("", AUDIENCE), (" ", AUDIENCE), (ISSUER, "")])
def test_blank_issuer_or_audience_is_refused(issuer: str, audience: str) -> None:
    with pytest.raises(ValueError, match="configured"):
        ClaimsPolicy(issuer=issuer, audience=audience)


def test_a_naive_clock_value_is_refused() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        validate_claims(claims(), policy(), datetime(2026, 11, 13, 12, 0, 0))


# ------------------------------------------------------------------ the verifier wrapper


def test_verifier_returns_the_validated_token_and_passes_the_token_to_the_source() -> None:
    source = FakeSource(claims())
    verifier = ClaimsTokenVerifier(source, policy(), fixed_clock())
    raw = fake_jwt()

    assert verifier.verify(raw).subject == USER_ID
    assert source.seen == [raw]


@pytest.mark.parametrize(
    "category",
    [AuthFailure.SIGNATURE, AuthFailure.ALGORITHM, AuthFailure.UNKNOWN_KEY, AuthFailure.MALFORMED],
)
def test_source_failures_keep_their_category(category: AuthFailure) -> None:
    verifier = ClaimsTokenVerifier(
        FakeSource(error=AuthenticationError(category)), policy(), fixed_clock()
    )

    with pytest.raises(AuthenticationError) as info:
        verifier.verify(fake_jwt())

    assert info.value.category is category


def test_claims_from_the_source_are_validated_again() -> None:
    verifier = ClaimsTokenVerifier(FakeSource(claims(exp=NOW_TS - 3600)), policy(), fixed_clock())

    with pytest.raises(AuthenticationError) as info:
        verifier.verify(fake_jwt())

    assert info.value.category is AuthFailure.EXPIRED


def test_the_clock_is_read_on_every_call() -> None:
    moments = iter([NOW, NOW + timedelta(days=1)])
    verifier = ClaimsTokenVerifier(FakeSource(claims()), policy(), lambda: next(moments))

    assert verifier.verify(fake_jwt()).subject == USER_ID
    with pytest.raises(AuthenticationError) as info:
        verifier.verify(fake_jwt())
    assert info.value.category is AuthFailure.EXPIRED


@pytest.mark.parametrize("token", ["", None, 5])
def test_empty_token_is_missing(token: object) -> None:
    source = FakeSource(claims())
    verifier = ClaimsTokenVerifier(source, policy(), fixed_clock())

    with pytest.raises(AuthenticationError) as info:
        verifier.verify(token)  # type: ignore[arg-type]

    assert info.value.category is AuthFailure.MISSING
    assert source.seen == []


def test_oversized_token_is_refused_before_it_reaches_the_source() -> None:
    source = FakeSource(claims())
    verifier = ClaimsTokenVerifier(source, policy(), fixed_clock())

    assert verifier.verify("a" * MAX_TOKEN_LENGTH).subject == USER_ID
    with pytest.raises(AuthenticationError) as info:
        verifier.verify("a" * (MAX_TOKEN_LENGTH + 1))

    assert info.value.category is AuthFailure.MALFORMED
    assert len(source.seen) == 1


@pytest.mark.parametrize(
    "error",
    [
        RecursionError(LEAK_MARKER),
        ValueError(LEAK_MARKER),
        KeyError(LEAK_MARKER),
        RuntimeError(f"bad token {LEAK_MARKER}"),
    ],
)
def test_unexpected_library_errors_become_a_clean_401_without_the_token(
    error: Exception,
) -> None:
    verifier = ClaimsTokenVerifier(FakeSource(error=error), policy(), fixed_clock())

    with pytest.raises(AuthenticationError) as info:
        verifier.verify(fake_jwt())

    exc = info.value
    assert exc.category is AuthFailure.MALFORMED
    everything = "".join(traceback.format_exception(exc)) + str(exc) + repr(exc)
    assert LEAK_MARKER not in everything
    assert exc.__suppress_context__ is True
