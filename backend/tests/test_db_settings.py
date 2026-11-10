"""Database settings: SecretStr masking, value-free errors, no os.environ influence (gate 3)."""

import traceback
from pathlib import Path

import pytest

from app.db.errors import DatabaseConfigError
from app.db.settings import DEFAULT_SSL_ROOT_CERT, database_settings_from_mapping
from tests.synthetic import TEST_REF, assert_no_secrets, mapping


def test_valid_mapping_loads_with_conservative_defaults() -> None:
    s = database_settings_from_mapping(mapping())
    assert s.environment == "test"
    assert s.supabase_project_ref == TEST_REF
    assert (s.pool_size, s.max_overflow) == (2, 2)
    assert s.ssl_root_cert == DEFAULT_SSL_ROOT_CERT


def test_secrets_are_masked_in_repr_str_and_dumps() -> None:
    s = database_settings_from_mapping(mapping())
    assert_no_secrets(repr(s) + str(s) + str(s.model_dump()) + s.model_dump_json())


def test_unrelated_secrets_in_the_file_are_ignored_not_stored() -> None:
    s = database_settings_from_mapping(mapping())
    assert not hasattr(s, "tenant_context_key")
    assert not hasattr(s, "nexoro_app_db_password")


def _rejected(values: dict[str, str]) -> DatabaseConfigError:
    with pytest.raises(DatabaseConfigError) as info:
        database_settings_from_mapping(values)
    exc = info.value
    assert_no_secrets(str(exc) + repr(exc) + "".join(traceback.format_exception(exc)))
    assert exc.__cause__ is None and exc.__suppress_context__
    return exc


def test_missing_admin_url_error_names_the_field_but_no_values() -> None:
    values = mapping()
    del values["DATABASE_ADMIN_URL"]
    exc = _rejected(values)
    assert "DATABASE_ADMIN_URL" in str(exc)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("ENVIRONMENT", "prod"),
        ("SUPABASE_PROJECT_REF", "Has Spaces"),
        ("DATABASE_POOL_SIZE", "0"),
        ("DATABASE_POOL_SIZE", "50"),
        ("DATABASE_MAX_OVERFLOW", "-1"),
        ("DATABASE_CONNECT_TIMEOUT", "0"),
        ("DATABASE_APPLICATION_NAME", "bad name!"),
    ],
)
def test_invalid_values_are_rejected_without_echoing_input(key: str, value: str) -> None:
    _rejected(mapping(**{key: value}))


def test_os_environ_is_never_consulted(monkeypatch: pytest.MonkeyPatch) -> None:
    values = mapping()
    del values["DATABASE_ADMIN_URL"]
    monkeypatch.setenv("DATABASE_ADMIN_URL", "postgresql://from-shell")
    monkeypatch.setenv("ENVIRONMENT", "production")
    _rejected(values)  # still missing: the shell variable was ignored


def test_relative_cert_path_resolves_against_backend_dir(tmp_path: Path) -> None:
    s = database_settings_from_mapping(mapping())
    assert s.resolved_ssl_root_cert(tmp_path) == tmp_path / "certs" / "supabase-ca.crt"


def test_absolute_cert_path_is_kept(tmp_path: Path) -> None:
    cert = tmp_path / "elsewhere.crt"
    s = database_settings_from_mapping(mapping(DATABASE_SSL_ROOT_CERT=str(cert)))
    assert s.resolved_ssl_root_cert(Path("/unused")) == cert
