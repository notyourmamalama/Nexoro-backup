"""Secret-safe database settings, loaded from an explicitly selected env file.

Design rules:
- Values come only from the mapping passed in (``read_env_file`` output). ``os.environ`` is never
  consulted, so a shell variable cannot override what the selected file says.
- Secrets are ``SecretStr``: masked in ``repr``/``str``.
- Pydantic validation errors are converted into ``DatabaseConfigError`` listing field names and
  error types only (``hide_input_in_errors`` plus re-raising ``from None``), because pydantic
  messages can otherwise echo input values.
"""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from app.core.env_files import BACKEND_DIR, EnvKind, read_env_file
from app.db.errors import DatabaseConfigError

DatabaseEnvironment = Literal["development", "test", "staging", "production"]

DEFAULT_SSL_ROOT_CERT = Path("certs") / "supabase-ca.crt"


class DatabaseSettings(BaseModel):
    """Connection settings for the Supabase admin (migration/bootstrap) connection."""

    model_config = ConfigDict(
        extra="ignore",
        frozen=True,
        populate_by_name=True,
        hide_input_in_errors=True,
    )

    environment: DatabaseEnvironment = Field(alias="ENVIRONMENT")
    supabase_project_ref: str = Field(
        alias="SUPABASE_PROJECT_REF", min_length=1, pattern=r"^[a-z0-9]+$"
    )
    database_admin_url: SecretStr = Field(alias="DATABASE_ADMIN_URL")

    # TLS: always verify-full. The root certificate path is configurable; relative paths are
    # resolved against the backend directory. There is no setting that weakens TLS.
    ssl_root_cert: Path = Field(default=DEFAULT_SSL_ROOT_CERT, alias="DATABASE_SSL_ROOT_CERT")

    # Conservative, configurable pool. Supabase's shared-pooler connection limits are unverified.
    pool_size: int = Field(default=2, ge=1, le=10, alias="DATABASE_POOL_SIZE")
    max_overflow: int = Field(default=2, ge=0, le=10, alias="DATABASE_MAX_OVERFLOW")
    pool_timeout_seconds: float = Field(default=10.0, gt=0, le=60, alias="DATABASE_POOL_TIMEOUT")
    pool_recycle_seconds: int = Field(default=1800, ge=60, le=3600, alias="DATABASE_POOL_RECYCLE")
    connect_timeout_seconds: int = Field(default=10, ge=1, le=60, alias="DATABASE_CONNECT_TIMEOUT")
    application_name: str = Field(
        default="nexoro-backend",
        alias="DATABASE_APPLICATION_NAME",
        pattern=r"^[A-Za-z0-9._-]{1,63}$",
    )

    def resolved_ssl_root_cert(self, backend_dir: Path = BACKEND_DIR) -> Path:
        """Absolute path of the CA certificate (relative paths resolve against the backend dir)."""
        path = self.ssl_root_cert
        return path if path.is_absolute() else (backend_dir / path)


# The only env names the database settings read. Callers that need nothing else (the guard, the
# inspection and capture tools, the migration runner) read just these, so an application password in
# the same file never enters their memory.
DATABASE_SETTING_KEYS: frozenset[str] = frozenset(
    field.alias for field in DatabaseSettings.model_fields.values() if field.alias
)


def database_settings_from_mapping(values: dict[str, str]) -> DatabaseSettings:
    """Validate settings from a mapping. Errors never include values."""
    cleaned = {k: v for k, v in values.items() if v != ""}
    try:
        return DatabaseSettings.model_validate(cleaned)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc'])}: {err['type']}" for err in exc.errors()
        )
        raise DatabaseConfigError(f"Invalid database settings ({problems})") from None


def load_database_settings(kind: EnvKind, backend_dir: Path = BACKEND_DIR) -> DatabaseSettings:
    """Load database settings from exactly one explicitly selected env file."""
    return database_settings_from_mapping(read_env_file(kind, backend_dir, DATABASE_SETTING_KEYS))
