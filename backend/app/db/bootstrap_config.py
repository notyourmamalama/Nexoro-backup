"""Configuration for the application role and the Stage 1.2 bootstrap.

Both models are validated from the explicitly selected env-file mapping (never ``os.environ``), with
value-free errors, like ``DatabaseSettings``.

- ``AppRoleSettings``: the ``nexoro_app`` password (``NEXORO_APP_DB_PASSWORD``), as ``SecretStr``.
- ``BootstrapConfig``: decision D4. Session timeouts are configurable within bounds. The connection
  limit has **no default**: the bootstrap refuses to apply until it is set explicitly (it is decided
  only after the real Supabase limits are checked in Stage 1.2b).
"""

import re

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from app.db.errors import DatabaseConfigError
from app.db.scram import MIN_PASSWORD_LENGTH

# Application-role password policy (Stage 1.2 review finding L-2). Generate the password with
#     python -c "import secrets; print(secrets.token_urlsafe(32))"
# (43 URL-safe characters from the operating system's CSPRNG). These rules are STRUCTURAL checks
# that reject obviously weak or hand-made values; they do not measure entropy, and a password that
# passes them is not thereby proven strong. Only CSPRNG generation provides that.
APP_PASSWORD_MIN_LENGTH = 40
APP_PASSWORD_MIN_DISTINCT = 16
APP_PASSWORD_MAX_CHAR_SHARE = 0.25  # no single character may exceed a quarter of the password
if APP_PASSWORD_MIN_LENGTH < MIN_PASSWORD_LENGTH:  # never weaker than the SCRAM module's floor
    raise RuntimeError("application password policy is weaker than the SCRAM minimum")

_DURATION = re.compile(r"^([1-9][0-9]{0,5})(ms|s|min)$")
_UNIT_MS = {"ms": 1, "s": 1000, "min": 60_000}

# (minimum ms, maximum ms) per timeout
TIMEOUT_BOUNDS_MS = {
    "statement_timeout": (1_000, 300_000),
    "idle_in_transaction_session_timeout": (1_000, 600_000),
    "lock_timeout": (100, 60_000),
}


def duration_ms(value: str) -> int:
    """Parse '15s', '500ms' or '2min' to milliseconds; raise ValueError otherwise."""
    match = _DURATION.fullmatch(value)
    if match is None:
        raise ValueError("duration must look like 500ms, 15s or 2min")
    return int(match.group(1)) * _UNIT_MS[match.group(2)]


def _value_free(model_name: str, exc: ValidationError) -> DatabaseConfigError:
    problems = "; ".join(
        f"{'.'.join(str(p) for p in err['loc'])}: {err['type']}" for err in exc.errors()
    )
    return DatabaseConfigError(f"Invalid {model_name} ({problems})")


class AppRoleSettings(BaseModel):
    """Credentials for the ``nexoro_app`` login role."""

    model_config = ConfigDict(extra="ignore", frozen=True, hide_input_in_errors=True)

    app_db_password: SecretStr = Field(alias="NEXORO_APP_DB_PASSWORD")


class BootstrapConfig(BaseModel):
    """Non-secret bootstrap settings (decision D4)."""

    model_config = ConfigDict(extra="ignore", frozen=True, hide_input_in_errors=True)

    connection_limit: int | None = Field(
        default=None, ge=1, le=100, alias="NEXORO_APP_CONNECTION_LIMIT"
    )
    statement_timeout: str = Field(default="15s", alias="NEXORO_APP_STATEMENT_TIMEOUT")
    idle_in_transaction_session_timeout: str = Field(
        default="30s", alias="NEXORO_APP_IDLE_IN_TRANSACTION_TIMEOUT"
    )
    lock_timeout: str = Field(default="5s", alias="NEXORO_APP_LOCK_TIMEOUT")

    def timeouts(self) -> dict[str, str]:
        return {
            "statement_timeout": self.statement_timeout,
            "idle_in_transaction_session_timeout": self.idle_in_transaction_session_timeout,
            "lock_timeout": self.lock_timeout,
        }


def app_role_settings_from_mapping(values: dict[str, str]) -> AppRoleSettings:
    cleaned = {k: v for k, v in values.items() if v != ""}
    try:
        settings = AppRoleSettings.model_validate(cleaned)
    except ValidationError as exc:
        raise _value_free("app role settings", exc) from None
    password = settings.app_db_password.get_secret_value()
    if len(password) < APP_PASSWORD_MIN_LENGTH:
        raise DatabaseConfigError(
            f"NEXORO_APP_DB_PASSWORD must be at least {APP_PASSWORD_MIN_LENGTH} characters"
        )
    if re.fullmatch(r"[\x21-\x7e]+", password) is None:
        raise DatabaseConfigError("NEXORO_APP_DB_PASSWORD must be printable ASCII without spaces")
    if len(set(password)) < APP_PASSWORD_MIN_DISTINCT:
        raise DatabaseConfigError(
            f"NEXORO_APP_DB_PASSWORD must contain at least {APP_PASSWORD_MIN_DISTINCT} distinct "
            "characters (generate it with secrets.token_urlsafe(32))"
        )
    if max(password.count(ch) for ch in set(password)) > APP_PASSWORD_MAX_CHAR_SHARE * len(
        password
    ):
        raise DatabaseConfigError(
            "NEXORO_APP_DB_PASSWORD repeats one character too often "
            "(generate it with secrets.token_urlsafe(32))"
        )
    return settings


def bootstrap_config_from_mapping(values: dict[str, str]) -> BootstrapConfig:
    cleaned = {k: v for k, v in values.items() if v != ""}
    try:
        config = BootstrapConfig.model_validate(cleaned)
    except ValidationError as exc:
        raise _value_free("bootstrap configuration", exc) from None
    for name, value in config.timeouts().items():
        try:
            ms = duration_ms(value)
        except ValueError:
            raise DatabaseConfigError(f"{name} must look like 500ms, 15s or 2min") from None
        low, high = TIMEOUT_BOUNDS_MS[name]
        if not low <= ms <= high:
            raise DatabaseConfigError(f"{name} must be between {low} ms and {high} ms")
    return config
