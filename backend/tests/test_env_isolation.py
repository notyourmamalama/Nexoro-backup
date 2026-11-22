"""Gates 5-6 plus security review H1: explicit env-file selection, literal values (no shell
interpolation), working-directory independence, and the suite never reading backend/.env."""

import os
from pathlib import Path

import pytest

from app.core.config import app_env_file
from app.core.env_files import (
    BACKEND_DIR,
    EnvFileMissingError,
    env_file_path,
    read_env_file,
    read_env_value,
)
from tests.synthetic import write_env


def test_env_files_are_absolute_and_fixed_per_kind() -> None:
    assert env_file_path("dev") == BACKEND_DIR / ".env"
    assert env_file_path("test") == BACKEND_DIR / ".env.test"
    assert env_file_path("test").is_absolute()


def test_missing_file_raises_with_kind_only(tmp_path: Path) -> None:
    with pytest.raises(EnvFileMissingError, match=r"'test' is missing: backend/\.env\.test"):
        read_env_file("test", tmp_path)


def test_reading_a_file_never_touches_os_environ(tmp_path: Path) -> None:
    write_env(tmp_path / ".env.test", {"NEXORO_SYNTHETIC_PROBE_VAR": "x"})
    assert read_env_file("test", tmp_path) == {"NEXORO_SYNTHETIC_PROBE_VAR": "x"}
    assert "NEXORO_SYNTHETIC_PROBE_VAR" not in os.environ


# ---- H1: shell variables can never alter values read from either env file ----


@pytest.mark.parametrize("kind", ["dev", "test"])
@pytest.mark.parametrize("reference", ["${NEXORO_SHELL_PROBE}", "${NEXORO_SHELL_PROBE:-fallback}"])
def test_shell_variables_are_not_interpolated_into_file_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, reference: str
) -> None:
    monkeypatch.setenv("NEXORO_SHELL_PROBE", "FROM-SHELL")
    name = ".env" if kind == "dev" else ".env.test"
    write_env(
        tmp_path / name,
        {"DATABASE_ADMIN_URL": f"literal{reference}", "SUPABASE_PROJECT_REF": reference},
    )
    values = read_env_file(kind, tmp_path)  # type: ignore[arg-type]
    assert values["DATABASE_ADMIN_URL"] == f"literal{reference}"
    assert "FROM-SHELL" not in "".join(values.values())
    single = read_env_value(kind, "SUPABASE_PROJECT_REF", tmp_path)  # type: ignore[arg-type]
    assert single == reference


def test_shell_variable_with_same_name_does_not_override_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_ADMIN_URL", "postgresql://from-shell")
    write_env(tmp_path / ".env.test", {"DATABASE_ADMIN_URL": "from-file"})
    assert read_env_file("test", tmp_path)["DATABASE_ADMIN_URL"] == "from-file"


# ---- single-value reads (dev ref) ----


def test_read_env_value_returns_only_the_requested_key(tmp_path: Path) -> None:
    write_env(tmp_path / ".env", {"SUPABASE_PROJECT_REF": "devref", "DATABASE_ADMIN_URL": "secret"})
    assert read_env_value("dev", "SUPABASE_PROJECT_REF", tmp_path) == "devref"
    assert read_env_value("dev", "MISSING_KEY", tmp_path) is None


def test_read_env_value_missing_file(tmp_path: Path) -> None:
    with pytest.raises(EnvFileMissingError):
        read_env_value("dev", "SUPABASE_PROJECT_REF", tmp_path)


# ---- working directory cannot change which files are used ----


def test_changing_working_directory_does_not_change_env_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_env(tmp_path / ".env", {"ENVIRONMENT": "production"})  # decoy in the new cwd
    write_env(tmp_path / ".env.test", {"ENVIRONMENT": "test"})
    monkeypatch.chdir(tmp_path)
    assert env_file_path("dev") == BACKEND_DIR / ".env"
    assert env_file_path("test") == BACKEND_DIR / ".env.test"
    monkeypatch.delenv("NEXORO_DISABLE_DOTENV")
    result = app_env_file()
    assert result is None or result == BACKEND_DIR / ".env"


# ---- the API settings never read backend/.env during tests ----


def test_dotenv_is_disabled_for_the_whole_test_session() -> None:
    assert os.environ.get("NEXORO_DISABLE_DOTENV") == "1"
    assert app_env_file() is None


def test_app_env_file_is_absolute_when_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NEXORO_DISABLE_DOTENV")
    result = app_env_file()
    assert result is None or (result.is_absolute() and result == BACKEND_DIR / ".env")


def test_keyed_read_matches_the_full_read_and_collects_nothing_else(tmp_path: Path) -> None:
    (tmp_path / ".env.test").write_text(
        "# comment\n"
        'export DATABASE_ADMIN_URL="postgresql://u:p@h:5432/d"\n'
        "SUPABASE_PROJECT_REF='abc'\n"
        "NEXORO_APP_DB_PASSWORD=sentinel-secret-value\n"
        "EMPTY=\n"
        "DUPE=1\n"
        "DUPE=2\n"
        "NOVALUE\n",
        encoding="utf-8",
    )
    keys = {"DATABASE_ADMIN_URL", "SUPABASE_PROJECT_REF", "EMPTY", "DUPE", "MISSING"}
    full = read_env_file("test", tmp_path)
    keyed = read_env_file("test", tmp_path, keys)
    assert keyed == {k: v for k, v in full.items() if k in keys}
    assert keyed["DUPE"] == "2" and "MISSING" not in keyed
    assert "NEXORO_APP_DB_PASSWORD" not in keyed
    assert "sentinel-secret-value" not in repr(keyed)
    assert read_env_file("test", tmp_path, set()) == {}
