"""Application configuration loaded from environment variables.

All configuration — and in later phases all secrets — comes from the environment
(or a local, git-ignored ``.env`` file). Nothing secret is hard-coded.

Database settings are deliberately *not* part of this class: they live in ``app.db.settings`` and
are loaded from an explicitly selected env file (see ``app.core.env_files``).
"""

import os
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from app.core.env_files import DISABLE_DOTENV_VAR, env_file_path

Environment = Literal["development", "test", "staging", "production"]


class Settings(BaseSettings):
    """Typed settings for the Nexoro API.

    No env file is read by default. ``get_settings()`` passes the dev file explicitly, and only when
    dotenv loading has not been disabled (the test suite disables it).
    """

    model_config = SettingsConfigDict(
        env_file=None,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    environment: Environment = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    # Browser origins allowed to call the API. Accepts a comma-separated env value.
    cors_origins: Annotated[list[str], NoDecode] = ["http://localhost:3000"]

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @model_validator(mode="after")
    def _forbid_wildcard_cors_outside_development(self) -> "Settings":
        if self.environment in ("staging", "production") and "*" in self.cors_origins:
            raise ValueError("Wildcard CORS origin is not allowed in staging or production")
        return self


def app_env_file() -> Path | None:
    """The env file the API reads locally: ``backend/.env``, unless dotenv loading is disabled.

    The path is absolute (never relative to the working directory). Returns ``None`` when
    ``NEXORO_DISABLE_DOTENV=1`` or when the file does not exist.
    """
    if os.environ.get(DISABLE_DOTENV_VAR) == "1":
        return None
    path = env_file_path("dev")
    return path if path.is_file() else None


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings (read once from the environment)."""
    return Settings(_env_file=app_env_file())
