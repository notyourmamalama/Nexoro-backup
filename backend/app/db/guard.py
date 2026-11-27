# ruff: noqa: E501 - prose docstrings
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

Staging (``require_staging_database``) is a SEPARATE guard with its own file, ``backend/.env.staging``,
selected only by an explicit ``--env staging``. It refuses unless the file exists (no fallback to the test,
dev or any other file), every database name is bound exactly once, ``ENVIRONMENT=staging``, the URL is valid
for the project ref, and the staging ref differs from the ref of every other environment file that exists
(test, dev, production: one that exists but has no readable ref refuses) and from the pinned production refs
below. Staging is never inferred from a URL, and the test guard refuses a test ref that equals staging's.
"""

from pathlib import Path
from typing import Final

from app.core.env_files import (
    BACKEND_DIR,
    PRODUCTION_FILE_NAME,
    EnvFileAmbiguousError,
    EnvFileMissingError,
    env_file_path,
    read_env_file,
    read_env_file_unambiguous,
    read_env_value,
    read_value_at,
)
from app.db.errors import DatabaseConfigError, StagingIsolationError, TestIsolationError
from app.db.settings import DATABASE_SETTING_KEYS, DatabaseSettings, database_settings_from_mapping
from app.db.url import build_admin_url

# Project refs of production databases, pinned in code. None exists yet: add the ref the day one is created.
# A staging run (and a staging runtime) refuses a project in this set, whatever its env file says.
KNOWN_PRODUCTION_PROJECT_REFS: frozenset[str] = frozenset()
# The existing Supabase projects, pinned (a project ref is an identifier, not a secret). Comparing env files
# alone proves nothing when this checkout does not hold the other environments' files (a worktree has none of
# them), so staging also refuses these by name, and the test guard refuses the staging project.
KNOWN_OTHER_PROJECT_REFS: Final = {"gilgovyarovgkwjxoaea": "dev", "qerahvviwqyadsipafnp": "test"}
KNOWN_STAGING_PROJECT_REFS: Final = frozenset({"duddzxdyknwjbxcfnhwr"})
SESSION_POOLER_PORT: Final = (
    5432  # staging runs in session mode only (transaction mode is port 6543)
)


def _other_environment_files(own: str, only: tuple[str, ...]) -> list[tuple[str, str]]:
    """(label, file name) of the other environments whose project ref must differ from ``own``'s."""
    files = {
        "dev": env_file_path("dev").name,
        "test": env_file_path("test").name,
        "staging": env_file_path("staging").name,
        "production": PRODUCTION_FILE_NAME,
    }
    return [(label, name) for label, name in files.items() if label != own and label in only]


def _refuse_colliding_refs(
    own: str,
    ref: str,
    others: tuple[str, ...],
    backend_dir: Path,
    error: type[Exception],
) -> None:
    """Refuse when ``ref`` equals the ref of another environment file that exists, or when such a file
    exists but its ref cannot be read (then the projects cannot be proven different)."""
    for label, name in _other_environment_files(own, others):
        path = backend_dir / name
        if not path.is_file():
            continue
        other = read_value_at(path, "SUPABASE_PROJECT_REF")
        if not other:
            raise error(
                f"{own} refused: backend/{name} has no SUPABASE_PROJECT_REF, so the {own} "
                f"project cannot be proven different from the {label} project"
            )
        if other == ref:
            raise error(f"{own} refused: the {own} project ref equals the {label} project ref")


def require_staging_isolation(settings: DatabaseSettings, backend_dir: Path = BACKEND_DIR) -> None:
    """The project in ``settings`` is not the test, dev or a production project (files that exist, and the
    pinned production refs). Used by the staging guard and by the staging worker and API."""
    ref = settings.supabase_project_ref
    if ref in KNOWN_PRODUCTION_PROJECT_REFS:
        raise StagingIsolationError("staging refused: the project is a known production project")
    if ref in KNOWN_OTHER_PROJECT_REFS:
        raise StagingIsolationError(
            f"staging refused: the project is the {KNOWN_OTHER_PROJECT_REFS[ref]} project"
        )
    _refuse_colliding_refs(
        "staging", ref, ("test", "dev", "production"), backend_dir, StagingIsolationError
    )


def refuse_staging_collision(settings: DatabaseSettings, backend_dir: Path = BACKEND_DIR) -> None:
    """For the staging worker and API: a staging runtime whose project is the test, dev or a production
    project is a configuration error (``DatabaseConfigError``), never a silent fallback."""
    if settings.environment != "staging":
        return
    try:
        require_staging_isolation(settings, backend_dir)
    except StagingIsolationError as refused:
        raise DatabaseConfigError(str(refused)) from None


def require_staging_database(backend_dir: Path = BACKEND_DIR) -> DatabaseSettings:
    """Return validated staging settings from ``backend/.env.staging`` only, or raise
    ``StagingIsolationError``. No fallback to any other file, no inference from a URL."""
    try:
        values = read_env_file_unambiguous("staging", backend_dir, DATABASE_SETTING_KEYS)
    except EnvFileMissingError:
        raise StagingIsolationError("staging refused: backend/.env.staging is missing") from None
    except EnvFileAmbiguousError as exc:
        raise StagingIsolationError(f"staging refused: {exc}") from None
    try:
        settings = database_settings_from_mapping(values)
        build_admin_url(settings)  # validates encoding and the username/project-ref match
    except DatabaseConfigError as exc:
        raise StagingIsolationError(f"staging refused: {exc}") from None
    if settings.environment != "staging":
        raise StagingIsolationError(
            "staging refused: ENVIRONMENT in backend/.env.staging must be 'staging'"
        )
    require_staging_isolation(settings, backend_dir)
    if build_admin_url(settings).port != SESSION_POOLER_PORT:
        raise StagingIsolationError(
            f"staging refused: use the session pooler (port {SESSION_POOLER_PORT}), not transaction mode"
        )
    return settings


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

    # a test run (migrations, teardown, DB fixtures) must never be able to reach staging or production
    _refuse_colliding_refs(
        "test",
        settings.supabase_project_ref,
        ("staging", "production"),
        backend_dir,
        TestIsolationError,
    )
    if settings.supabase_project_ref in KNOWN_PRODUCTION_PROJECT_REFS:
        raise TestIsolationError(
            "Database tests refused: the test project is a known production project"
        )
    if settings.supabase_project_ref in KNOWN_STAGING_PROJECT_REFS:
        raise TestIsolationError("Database tests refused: the test project is the staging project")
    return settings
