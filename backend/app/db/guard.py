"""Part C test-isolation guard (docs/PHASE1_SETUP.md).

Database tests may run only against the isolated ``nexoro-test`` project. The guard loads settings
from ``backend/.env.test`` **only** and refuses unless all of these hold:

1. ``backend/.env.test`` exists (no fallback to ``backend/.env``, ever);
2. ``ENVIRONMENT=test``;
3. the connection URL is valid and its username is ``postgres.<SUPABASE_PROJECT_REF>`` (ref match);
4. the test project ref differs from the dev project ref in ``backend/.env``. If ``backend/.env``
   exists but its ref cannot be read, the guard refuses (it cannot prove the projects differ). If it
   does not exist (e.g. CI), there is no dev project to collide with. Only the dev ref is read; no
   other dev value is loaded.

Paths derive from the code's location, so changing the working directory cannot redirect the guard.
Destructive fixtures must call ``require_test_database`` again immediately before acting.
"""

from pathlib import Path

from app.core.env_files import (
    BACKEND_DIR,
    EnvFileMissingError,
    env_file_path,
    read_env_file,
    read_env_value,
)
from app.db.errors import DatabaseConfigError, TestIsolationError
from app.db.settings import DATABASE_SETTING_KEYS, DatabaseSettings, database_settings_from_mapping
from app.db.url import build_admin_url


def require_test_database(backend_dir: Path = BACKEND_DIR) -> DatabaseSettings:
    """Return validated test-project settings, or raise ``TestIsolationError``."""
    try:
        values = read_env_file("test", backend_dir, DATABASE_SETTING_KEYS)
    except EnvFileMissingError:
        raise TestIsolationError("Database tests refused: backend/.env.test is missing") from None

    try:
        settings = database_settings_from_mapping(values)
        build_admin_url(settings)  # validates encoding and the username/project-ref match
    except DatabaseConfigError as exc:
        raise TestIsolationError(f"Database tests refused: {exc}") from None

    if settings.environment != "test":
        raise TestIsolationError(
            "Database tests refused: ENVIRONMENT in backend/.env.test must be 'test'"
        )

    if env_file_path("dev", backend_dir).is_file():
        dev_ref = read_env_value("dev", "SUPABASE_PROJECT_REF", backend_dir)
        if not dev_ref:
            raise TestIsolationError(
                "Database tests refused: backend/.env exists but has no SUPABASE_PROJECT_REF, "
                "so the test project cannot be proven different from the dev project"
            )
        if dev_ref == settings.supabase_project_ref:
            raise TestIsolationError(
                "Database tests refused: the test project ref equals the dev project ref"
            )

    return settings
