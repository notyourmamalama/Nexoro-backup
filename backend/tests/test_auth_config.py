"""Token-verification settings (AUTH-C1): configurable, bounded, no secrets, no env files."""

import pytest
from pydantic import ValidationError

from app.core.config import Settings


def _settings(**values: object) -> Settings:
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "ENVIRONMENT",
        "SUPABASE_URL",
        "AUTH_JWT_ISSUER",
        "AUTH_JWT_AUDIENCE",
        "AUTH_CLOCK_LEEWAY_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)


def test_defaults_leave_the_project_unconfigured() -> None:
    settings = _settings()

    assert settings.supabase_url is None
    assert settings.auth_jwt_issuer is None
    assert settings.expected_issuer is None
    assert settings.auth_jwt_audience == "authenticated"
    assert settings.auth_clock_leeway_seconds == 30


def test_issuer_is_derived_from_the_project_url() -> None:
    settings = _settings(supabase_url="https://abc.supabase.co/")

    assert settings.supabase_url == "https://abc.supabase.co"
    assert settings.expected_issuer == "https://abc.supabase.co/auth/v1"


def test_an_explicit_issuer_wins_over_the_derived_one() -> None:
    settings = _settings(
        supabase_url="https://abc.supabase.co", auth_jwt_issuer="https://issuer.example.test/x/"
    )

    assert settings.expected_issuer == "https://issuer.example.test/x"


def test_values_come_from_environment_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUPABASE_URL", "https://env.supabase.co")
    monkeypatch.setenv("AUTH_JWT_AUDIENCE", "custom-aud")
    monkeypatch.setenv("AUTH_CLOCK_LEEWAY_SECONDS", "10")

    settings = _settings()

    assert settings.expected_issuer == "https://env.supabase.co/auth/v1"
    assert settings.auth_jwt_audience == "custom-aud"
    assert settings.auth_clock_leeway_seconds == 10


@pytest.mark.parametrize("blank", ["", "   "])
def test_a_blank_url_means_not_configured(blank: str) -> None:
    settings = _settings(supabase_url=blank, auth_jwt_issuer=blank)

    assert settings.supabase_url is None and settings.expected_issuer is None


@pytest.mark.parametrize("leeway", [0, 1, 60])
def test_leeway_up_to_sixty_seconds_is_accepted(leeway: int) -> None:
    assert _settings(auth_clock_leeway_seconds=leeway).auth_clock_leeway_seconds == leeway


@pytest.mark.parametrize("leeway", [-1, 61, 300])
def test_leeway_above_sixty_seconds_is_refused(leeway: int) -> None:
    with pytest.raises(ValidationError):
        _settings(auth_clock_leeway_seconds=leeway)


@pytest.mark.parametrize("audience", ["", "  ", " authenticated", "authenticated "])
def test_blank_or_padded_audience_is_refused(audience: str) -> None:
    with pytest.raises(ValidationError):
        _settings(auth_jwt_audience=audience)


@pytest.mark.parametrize(
    "url",
    [
        "ftp://abc.supabase.co",
        "abc.supabase.co",
        "https://",
        "https:///path",
        "https://user:pw@abc.supabase.co",
        "https://abc.supabase.co?x=1",
        "https://abc.supabase.co#frag",
        "https://abc.supabase.co:notaport",
        "https://abc supabase.co",
        "http://abc.supabase.co",
    ],
)
def test_unsafe_urls_are_refused_for_both_url_settings(url: str) -> None:
    with pytest.raises(ValidationError):
        _settings(supabase_url=url)
    with pytest.raises(ValidationError):
        _settings(auth_jwt_issuer=url)


def test_plain_http_is_allowed_only_for_a_local_host_outside_production() -> None:
    assert _settings(supabase_url="http://localhost:54321").expected_issuer == (
        "http://localhost:54321/auth/v1"
    )
    assert _settings(supabase_url="http://127.0.0.1:54321").supabase_url is not None
    assert _settings(supabase_url="http://[::1]:54321").supabase_url is not None
    for environment in ("staging", "production"):
        with pytest.raises(ValidationError):
            _settings(environment=environment, supabase_url="http://localhost:54321")


def test_a_rejected_url_is_never_echoed_in_the_error() -> None:
    with pytest.raises(ValidationError) as info:
        _settings(supabase_url="https://user:SYNTHETIC-PW-123@abc.supabase.co")

    assert "SYNTHETIC-PW-123" not in str(info.value)


def test_a_wrongly_typed_url_value_is_never_echoed_in_the_error() -> None:
    # A field-level type error would normally print the offending input.
    with pytest.raises(ValidationError) as info:
        _settings(auth_jwt_issuer=["https://user:SYNTHETIC-PW-456@abc.supabase.co"])

    assert "SYNTHETIC-PW-456" not in str(info.value)
