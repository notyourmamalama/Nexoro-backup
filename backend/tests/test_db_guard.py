"""Gates 4-5: Part C guard. Missing .env.test, wrong environment, ref mismatches, no dev fallback.

All files are synthetic and live in pytest's tmp_path; the real backend/.env files are never read.
"""

from collections.abc import Collection
from pathlib import Path
from unittest.mock import patch

import pytest

from app.core.env_files import EnvFileMissingError, EnvKind, read_env_file
from app.db.errors import TestIsolationError
from app.db.guard import require_test_database
from app.db.settings import load_database_settings
from tests.synthetic import (
    DEV_DB_PASSWORD_ENC,
    DEV_REF,
    TEST_APP_PASSWORD,
    TEST_REF,
    admin_url,
    assert_no_secrets,
    mapping,
    write_env,
)


def _dev_values() -> dict[str, str]:
    return mapping(
        ENVIRONMENT="development",
        SUPABASE_PROJECT_REF=DEV_REF,
        SUPABASE_URL=f"https://{DEV_REF}.supabase.co",
        DATABASE_ADMIN_URL=admin_url(ref=DEV_REF, password_enc=DEV_DB_PASSWORD_ENC),
    )


def _refused(backend_dir: Path, reason: str) -> None:
    with pytest.raises(TestIsolationError) as info:
        require_test_database(backend_dir)
    assert reason in str(info.value)
    assert_no_secrets(str(info.value) + repr(info.value))
    assert info.value.__cause__ is None


def test_valid_test_config_with_distinct_dev_project_passes(tmp_path: Path) -> None:
    write_env(tmp_path / ".env.test", mapping())
    write_env(tmp_path / ".env", _dev_values())
    settings = require_test_database(tmp_path)
    assert settings.environment == "test"
    assert settings.supabase_project_ref == TEST_REF


def test_passes_when_no_dev_file_exists(tmp_path: Path) -> None:
    write_env(tmp_path / ".env.test", mapping())
    assert require_test_database(tmp_path).supabase_project_ref == TEST_REF


def test_missing_env_test_is_refused_even_when_dev_env_exists(tmp_path: Path) -> None:
    # A valid-looking dev file (even claiming ENVIRONMENT=test) must never be used as a fallback.
    write_env(tmp_path / ".env", mapping(SUPABASE_PROJECT_REF=TEST_REF))
    _refused(tmp_path, "backend/.env.test is missing")


def test_no_fallback_in_the_loader_either(tmp_path: Path) -> None:
    write_env(tmp_path / ".env", _dev_values())
    with pytest.raises(EnvFileMissingError):
        load_database_settings("test", tmp_path)


def test_wrong_environment_is_refused(tmp_path: Path) -> None:
    write_env(tmp_path / ".env.test", mapping(ENVIRONMENT="development"))
    _refused(tmp_path, "must be 'test'")


def test_shell_environment_cannot_override_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_env(tmp_path / ".env.test", mapping(ENVIRONMENT="development"))
    monkeypatch.setenv("ENVIRONMENT", "test")
    _refused(tmp_path, "must be 'test'")


def test_url_username_not_matching_project_ref_is_refused(tmp_path: Path) -> None:
    write_env(tmp_path / ".env.test", mapping(DATABASE_ADMIN_URL=admin_url(ref=DEV_REF)))
    _refused(tmp_path, "project reference mismatch")


def test_test_ref_equal_to_dev_ref_is_refused(tmp_path: Path) -> None:
    write_env(tmp_path / ".env.test", mapping())
    write_env(tmp_path / ".env", mapping(ENVIRONMENT="development"))  # same ref as the test file
    _refused(tmp_path, "equals the dev project ref")


def test_dev_file_without_ref_is_refused(tmp_path: Path) -> None:
    write_env(tmp_path / ".env.test", mapping())
    dev = _dev_values()
    del dev["SUPABASE_PROJECT_REF"]
    write_env(tmp_path / ".env", dev)
    _refused(tmp_path, "cannot be proven different")


def test_malformed_test_url_is_refused(tmp_path: Path) -> None:
    write_env(
        tmp_path / ".env.test",
        mapping(DATABASE_ADMIN_URL=admin_url(password_enc="Synth@Test12345")),
    )
    _refused(tmp_path, "exactly one structural '@'")


def test_shell_variables_cannot_alter_test_credentials_via_interpolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The file defers ENVIRONMENT to the shell; with interpolation disabled the literal text is
    # used, which is not 'test', so the guard refuses (security review H1).
    write_env(tmp_path / ".env.test", mapping(ENVIRONMENT="${NEXORO_SHELL_ENV}"))
    monkeypatch.setenv("NEXORO_SHELL_ENV", "test")
    with pytest.raises(TestIsolationError):
        require_test_database(tmp_path)


def test_shell_cannot_supply_a_project_ref_through_interpolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_env(tmp_path / ".env.test", mapping(SUPABASE_PROJECT_REF="${NEXORO_SHELL_REF}"))
    monkeypatch.setenv("NEXORO_SHELL_REF", TEST_REF)
    _refused(tmp_path, "SUPABASE_PROJECT_REF")


def test_guard_reads_only_the_dev_ref_not_the_whole_dev_file(tmp_path: Path) -> None:
    write_env(tmp_path / ".env.test", mapping())
    write_env(tmp_path / ".env", _dev_values())

    def only_test_file(
        kind: EnvKind, backend_dir: Path, keys: Collection[str] | None = None
    ) -> dict[str, str]:
        assert kind == "test", "guard must not load the whole dev env file"
        return read_env_file(kind, backend_dir, keys)

    with patch("app.db.guard.read_env_file", side_effect=only_test_file):
        assert require_test_database(tmp_path).supabase_project_ref == TEST_REF


def test_working_directory_with_decoy_files_cannot_satisfy_the_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = tmp_path / "backend"
    decoy_cwd = tmp_path / "elsewhere"
    backend.mkdir()
    decoy_cwd.mkdir()
    write_env(decoy_cwd / ".env.test", mapping())  # valid-looking, but in the wrong place
    monkeypatch.chdir(decoy_cwd)
    _refused(backend, "backend/.env.test is missing")


def test_incomplete_test_config_is_refused(tmp_path: Path) -> None:
    values = mapping()
    del values["DATABASE_ADMIN_URL"]
    write_env(tmp_path / ".env.test", values)
    _refused(tmp_path, "DATABASE_ADMIN_URL")


def test_guard_never_collects_the_application_password(tmp_path: Path) -> None:
    """The guard needs only database settings; the app role's password must not enter memory."""
    write_env(tmp_path / ".env.test", mapping())
    returned: list[dict[str, str]] = []

    def spy(
        kind: EnvKind, backend_dir: Path, keys: Collection[str] | None = None
    ) -> dict[str, str]:
        values = read_env_file(kind, backend_dir, keys)
        returned.append(values)
        return values

    with patch("app.db.guard.read_env_file", side_effect=spy):
        require_test_database(tmp_path)
    assert len(returned) == 1
    assert "NEXORO_APP_DB_PASSWORD" not in returned[0]
    assert TEST_APP_PASSWORD not in repr(returned[0])
    assert returned[0]  # the database settings themselves were read
