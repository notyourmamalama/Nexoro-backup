"""Application-role and bootstrap configuration (D4): parsing, bounds, value-free errors."""

import re
import traceback
from pathlib import Path

import pytest

from app.db.bootstrap_config import (
    TIMEOUT_BOUNDS_MS,
    app_role_settings_from_mapping,
    bootstrap_config_from_mapping,
    duration_ms,
)
from app.db.errors import DatabaseConfigError
from tests.synthetic import TEST_APP_PASSWORD, assert_no_secrets, mapping


@pytest.mark.parametrize(
    ("value", "expected"),
    [("1ms", 1), ("500ms", 500), ("15s", 15_000), ("2min", 120_000), ("999999ms", 999_999)],
)
def test_duration_parsing(value: str, expected: int) -> None:
    assert duration_ms(value) == expected


@pytest.mark.parametrize(
    "value", ["", "0s", "15", "15 s", "15S", "1h", "-5s", "1.5s", "05s", "1000000ms", "15s;"]
)
def test_malformed_durations_are_rejected(value: str) -> None:
    with pytest.raises(ValueError):
        duration_ms(value)


def test_defaults_have_no_connection_limit_and_conservative_timeouts() -> None:
    config = bootstrap_config_from_mapping({})
    assert config.connection_limit is None
    assert config.timeouts() == {
        "statement_timeout": "15s",
        "idle_in_transaction_session_timeout": "30s",
        "lock_timeout": "5s",
    }
    for name, value in config.timeouts().items():
        low, high = TIMEOUT_BOUNDS_MS[name]
        assert low <= duration_ms(value) <= high


def test_empty_values_count_as_unset() -> None:
    config = bootstrap_config_from_mapping(
        {"NEXORO_APP_CONNECTION_LIMIT": "", "NEXORO_APP_LOCK_TIMEOUT": ""}
    )
    assert config.connection_limit is None
    assert config.lock_timeout == "5s"


@pytest.mark.parametrize(("name", "bounds"), list(TIMEOUT_BOUNDS_MS.items()))
def test_timeout_bounds_are_inclusive(name: str, bounds: tuple[int, int]) -> None:
    alias = {
        "statement_timeout": "NEXORO_APP_STATEMENT_TIMEOUT",
        "idle_in_transaction_session_timeout": "NEXORO_APP_IDLE_IN_TRANSACTION_TIMEOUT",
        "lock_timeout": "NEXORO_APP_LOCK_TIMEOUT",
    }[name]
    low, high = bounds
    assert bootstrap_config_from_mapping({alias: f"{low}ms"}).timeouts()[name] == f"{low}ms"
    assert bootstrap_config_from_mapping({alias: f"{high}ms"}).timeouts()[name] == f"{high}ms"
    for bad in (f"{low - 1}ms" if low > 1 else "0ms", f"{high + 1}ms"):
        with pytest.raises(DatabaseConfigError):
            bootstrap_config_from_mapping({alias: bad})


def test_bootstrap_config_ignores_secrets_and_never_echoes_them() -> None:
    config = bootstrap_config_from_mapping(mapping(NEXORO_APP_CONNECTION_LIMIT="5"))
    assert config.connection_limit == 5
    assert_no_secrets(repr(config) + str(config))


# ---- application role password ----


def test_app_password_is_loaded_as_secret() -> None:
    settings = app_role_settings_from_mapping(mapping())
    assert settings.app_db_password.get_secret_value() == TEST_APP_PASSWORD
    assert_no_secrets(repr(settings) + str(settings))


@pytest.mark.parametrize(
    ("value", "rule"),
    [
        ("", "NEXORO_APP_DB_PASSWORD: missing"),
        ("Synth-short-12345", "at least 40"),
        ("Synth has spaces 12345 " + "x" * 20, "printable ASCII"),
        ("Synth-ünicode-12345-" + "x" * 20, "printable ASCII"),
    ],
)
def test_unsuitable_app_passwords_are_rejected_without_the_value(value: str, rule: str) -> None:
    with pytest.raises(DatabaseConfigError, match=rule) as info:
        app_role_settings_from_mapping(mapping(NEXORO_APP_DB_PASSWORD=value))
    exc = info.value
    text = str(exc) + repr(exc) + "".join(traceback.format_exception(exc))
    assert_no_secrets(text)
    if value:
        assert value not in text
    assert exc.__cause__ is None


# ---- backend/.env.example documents the four D4 settings truthfully ----

ENV_EXAMPLE = Path(__file__).resolve().parents[1] / ".env.example"
D4_KEYS = (
    "NEXORO_APP_CONNECTION_LIMIT",
    "NEXORO_APP_STATEMENT_TIMEOUT",
    "NEXORO_APP_IDLE_IN_TRANSACTION_TIMEOUT",
    "NEXORO_APP_LOCK_TIMEOUT",
)


def _example_values() -> dict[str, str]:
    values = {}
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"# (NEXORO_APP_[A-Z_]+)=(\S*)", line)
        if match and match.group(1) in D4_KEYS:
            values[match.group(1)] = match.group(2)
    return values


def test_env_example_lists_all_four_settings_with_valid_example_values() -> None:
    values = _example_values()
    assert set(values) == set(D4_KEYS)
    config = bootstrap_config_from_mapping(values)  # examples pass the real validation
    assert config.connection_limit is not None and 1 <= config.connection_limit <= 100
    defaults = bootstrap_config_from_mapping({}).timeouts()
    assert config.timeouts() == defaults  # the timeout examples are exactly the defaults


def test_env_example_documents_mandatory_limit_bounds_and_defaults() -> None:
    text = ENV_EXAMPLE.read_text(encoding="utf-8")
    assert "NEXORO_APP_CONNECTION_LIMIT is MANDATORY" in text
    assert "no default" in text and "1-100" in text
    assert "default 15s; allowed 1s to 300s" in text
    assert "default 30s; allowed 1s to 600s" in text
    assert "default 5s; allowed 100ms to 60s" in text
    # The documented bounds are the enforced ones.
    assert TIMEOUT_BOUNDS_MS == {
        "statement_timeout": (1_000, 300_000),
        "idle_in_transaction_session_timeout": (1_000, 600_000),
        "lock_timeout": (100, 60_000),
    }


def test_env_example_contains_no_secret_values() -> None:
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"#? ?([A-Z_]*(?:PASSWORD|KEY|SECRET)[A-Z_]*)=(.*)", line)
        if match:
            assert match.group(2).startswith("<") or match.group(2) == "", match.group(1)


# ---- L-2: structural application-password policy ----


@pytest.mark.parametrize(
    ("value", "rule"),
    [
        ("Synth-" + "x" * 34, "distinct characters"),  # 40 chars, only 9 distinct
        ("Synth-abcdefghijklmnop-" + "Z" * 17, "repeats one character"),  # 'Z' > 25 %
        ("Synth0123456789abcdefghijklmnopqrstuv", "at least 40"),  # 37 chars
    ],
)
def test_structurally_weak_app_passwords_are_rejected(value: str, rule: str) -> None:
    with pytest.raises(DatabaseConfigError, match=rule) as info:
        app_role_settings_from_mapping(mapping(NEXORO_APP_DB_PASSWORD=value))
    text = str(info.value) + repr(info.value) + "".join(traceback.format_exception(info.value))
    assert value not in text
    assert info.value.__cause__ is None


def test_csprng_generated_passwords_always_pass() -> None:
    import secrets

    for _ in range(200):
        app_role_settings_from_mapping(mapping(NEXORO_APP_DB_PASSWORD=secrets.token_urlsafe(32)))


def test_policy_is_never_weaker_than_the_scram_minimum() -> None:
    from app.db import bootstrap_config
    from app.db.scram import MIN_PASSWORD_LENGTH

    assert bootstrap_config.APP_PASSWORD_MIN_LENGTH >= MIN_PASSWORD_LENGTH
    assert bootstrap_config.APP_PASSWORD_MIN_LENGTH == 40
    assert bootstrap_config.APP_PASSWORD_MIN_DISTINCT == 16
    assert bootstrap_config.APP_PASSWORD_MAX_CHAR_SHARE == 0.25


def test_env_example_documents_password_generation() -> None:
    text = ENV_EXAMPLE.read_text(encoding="utf-8")
    assert "secrets.token_urlsafe(32)" in text
    assert "at least 40 characters" in text and "at least 16 distinct" in text
