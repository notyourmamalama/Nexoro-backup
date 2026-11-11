"""Gates 1-3: malformed/unencoded URLs, project-ref and username mismatches, secret redaction."""

import traceback
from unittest.mock import patch

import pytest
from sqlalchemy.exc import ArgumentError

from app.db.errors import DatabaseConfigError
from app.db.settings import DatabaseSettings, database_settings_from_mapping
from app.db.url import DRIVERNAME, build_admin_url
from tests.synthetic import (
    DEV_REF,
    POOLER_HOST,
    TEST_DB_PASSWORD,
    TEST_REF,
    admin_url,
    assert_no_secrets,
    mapping,
)


def _settings(url: str) -> DatabaseSettings:
    return database_settings_from_mapping(mapping(DATABASE_ADMIN_URL=url))


def _rejected(url: str, expected_rule: str) -> DatabaseConfigError:
    with pytest.raises(DatabaseConfigError) as info:
        build_admin_url(_settings(url))
    exc = info.value
    assert expected_rule in str(exc)
    # No secret in the message, repr, or full formatted traceback; no chained exception.
    assert_no_secrets(str(exc) + repr(exc) + "".join(traceback.format_exception(exc)))
    assert exc.__cause__ is None
    return exc


def test_valid_url_is_rebuilt_with_the_psycopg_driver() -> None:
    url = build_admin_url(_settings(admin_url()))
    assert url.drivername == DRIVERNAME
    assert url.username == f"postgres.{TEST_REF}"
    assert url.password == TEST_DB_PASSWORD  # decoded from %XX
    assert url.host == POOLER_HOST
    assert url.port == 5432
    assert url.database == "postgres"
    assert not url.query


def test_rebuilt_url_never_renders_the_password() -> None:
    url = build_admin_url(_settings(admin_url()))
    assert_no_secrets(str(url) + repr(url))


@pytest.mark.parametrize(
    ("password", "rule"),
    [
        ("Synth@Test#Pw/12345", "exactly one structural '@'"),  # raw '@' (the Stage 1.0 failure)
        ("Synth%40Test#Pw12345", "fully percent-encoded"),  # raw '#'
        ("Synth%40Test/Pw12345", "fully percent-encoded"),  # raw '/'
        ("Synth%40Test Pw12345", "fully percent-encoded"),  # raw space
        ("Synth%4GTest12345", "fully percent-encoded"),  # invalid %XX escape
        ("Synth:Test12345", "exactly one ':'"),  # raw ':'
    ],
)
def test_unencoded_or_malformed_passwords_are_rejected(password: str, rule: str) -> None:
    _rejected(admin_url(password_enc=password), rule)


def test_empty_password_is_rejected() -> None:
    _rejected(f"postgresql://postgres.{TEST_REF}:@{POOLER_HOST}:5432/postgres", "non-empty")


@pytest.mark.parametrize(
    ("url", "rule"),
    [
        ("mysql://u:p@h:1/postgres", "scheme"),
        ("no-scheme-at-all", "scheme"),
        (
            f"postgresql://postgres.{TEST_REF}:Synth%40Test%23Pw%2F12345@{POOLER_HOST}/postgres",
            "port",
        ),
        (
            f"postgresql://postgres.{TEST_REF}:Synth%40Test%23Pw%2F12345@{POOLER_HOST}:5432/other",
            "database",
        ),
        (
            f"postgresql://postgres.{TEST_REF}:Synth%40Test%23Pw%2F12345@evil.example.com:5432/postgres",
            "host",
        ),
    ],
)
def test_structural_problems_are_rejected(url: str, rule: str) -> None:
    _rejected(url, rule)


def test_project_ref_mismatch_is_rejected() -> None:
    # URL username belongs to the dev project while SUPABASE_PROJECT_REF says test.
    _rejected(admin_url(ref=DEV_REF), "project reference mismatch")


def test_plain_postgres_username_is_rejected() -> None:
    url = f"postgresql://postgres:Synth%40Test%23Pw%2F12345@{POOLER_HOST}:5432/postgres"
    _rejected(url, "project reference mismatch")


@pytest.mark.parametrize(
    "query", ["sslmode=disable", "sslmode=require", "sslrootcert=x.crt", "SSLMODE=prefer"]
)
def test_tls_options_in_url_are_rejected(query: str) -> None:
    _rejected(admin_url() + "?" + query, "query parameters (including TLS options)")


def test_other_query_parameters_are_rejected() -> None:
    _rejected(admin_url() + "?application_name=x", "query parameters (including TLS options)")


# ---- security review M1 / P2: ports, encodings, hosts ----


def _url_with_port(port: str) -> str:
    return f"postgresql://postgres.{TEST_REF}:Synth%40Test12345@{POOLER_HOST}:{port}/postgres"


@pytest.mark.parametrize("port", ["abc", "0", "65536", "99999", "-1", "5432x", "", "123456"])
def test_malformed_or_out_of_range_ports_are_rejected_cleanly(port: str) -> None:
    # 'abc' previously escaped as an unhandled ValueError (finding M1).
    _rejected(_url_with_port(port), "port must be explicit and between 1 and 65535")


@pytest.mark.parametrize("error", [ValueError("synthetic"), ArgumentError("synthetic")])
def test_any_parser_error_becomes_a_clean_config_error(error: Exception) -> None:
    # Defence in depth (finding M1): even if make_url raises after the up-front checks pass, the
    # caller sees DatabaseConfigError with no chained exception, never a raw ValueError.
    with patch("app.db.url.make_url", side_effect=error):
        try:
            build_admin_url(_settings(admin_url()))
        except Exception as exc:  # broad on purpose: the exact type is asserted below
            caught: BaseException = exc
        else:
            pytest.fail("expected DatabaseConfigError; nothing was raised")
    assert type(caught) is DatabaseConfigError
    assert "not a parseable connection URL" in str(caught)
    assert_no_secrets(str(caught) + repr(caught) + "".join(traceback.format_exception(caught)))
    assert caught.__cause__ is None


@pytest.mark.parametrize("port", ["1", "5432", "6543", "65535"])
def test_valid_ports_are_accepted(port: str) -> None:
    assert build_admin_url(_settings(_url_with_port(port))).port == int(port)


@pytest.mark.parametrize(
    ("password", "rule"),
    [
        ("Synth%00Test12345", "control characters"),  # NUL
        ("Synth%0ATest12345", "control characters"),  # newline
        ("Synth%7FTest12345", "control characters"),  # DEL
        ("Synth%FFTest12345", "not valid UTF-8"),  # invalid UTF-8 byte
        ("Synth%C3Test12345", "not valid UTF-8"),  # truncated UTF-8 sequence
        ("Synth%ZZTest12345", "fully percent-encoded"),  # invalid escape
        ("Synth%4", "fully percent-encoded"),  # truncated escape
    ],
)
def test_invalid_percent_encodings_are_rejected(password: str, rule: str) -> None:
    _rejected(admin_url(password_enc=password), rule)


def test_valid_utf8_percent_encoding_is_accepted() -> None:
    url = build_admin_url(_settings(admin_url(password_enc="Synth%C3%A9Test12345")))
    assert url.password == "SynthéTest12345"


def test_encoded_username_is_rejected() -> None:
    # The username must be exactly postgres.<ref>; percent-encoded look-alikes are refused.
    url = f"postgresql://postgres%2E{TEST_REF}:Synth%40Test12345@{POOLER_HOST}:5432/postgres"
    _rejected(url, "project reference mismatch")


@pytest.mark.parametrize(
    "host",
    [f"db.{TEST_REF}.supabase.co", f"db.{DEV_REF}.supabase.co", "pooler.supabase.com.evil.example"],
)
def test_non_pooler_hosts_including_direct_database_hosts_are_rejected(host: str) -> None:
    _rejected(admin_url(host=host), "shared-pooler host")
