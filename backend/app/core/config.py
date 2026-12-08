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
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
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
        # A rejected URL value (it could carry credentials) must never be echoed in an error.
        hide_input_in_errors=True,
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

    # --- Access-token verification (Phase 2, AUTH-C1). Non-secret values only: no keys. ---
    # The Supabase project URL, e.g. ``https://<project-ref>.supabase.co``. ``None`` means "not
    # configured": the API must then refuse to build a token verifier (fail closed).
    supabase_url: str | None = None
    # The exact ``iss`` a token must carry. When unset it is derived from ``supabase_url`` (see
    # ``expected_issuer``). UNVERIFIED ASSUMPTION: Supabase's public documentation shows
    # ``<project url>/auth/v1`` as the issuer, but this has NOT been checked against a real token
    # of this project. Confirm it (or set AUTH_JWT_ISSUER explicitly) before relying on it.
    auth_jwt_issuer: str | None = None
    # The exact ``aud`` a token must carry. UNVERIFIED ASSUMPTION: "authenticated" is the value
    # commonly used for Supabase user tokens; no public page read for this work states it and it
    # has NOT been checked against a real token of this project. Confirm before relying on it.
    auth_jwt_audience: str = "authenticated"
    # Tolerated clock difference for ``exp``/``nbf``/``iat``. Capped at 60 seconds (hard limit).
    auth_clock_leeway_seconds: int = Field(default=30, ge=0, le=60)
    # The signing algorithms tokens may use: a comma-separated subset of ``ES256`` and ``RS256``
    # (asymmetric only; HS256 is never accepted). Deliberately NO default: the algorithm of this
    # project's signing keys has NOT been verified, and token verification stays switched off
    # (fail closed) until it is set. See ``app.core.security.signature.build_token_verifier``.
    auth_jwt_algorithms: str | None = None
    # Client invitations (S8-T07). The service-role key can create and delete any sign-in user: the
    # API holds it (never the worker or the browser), and only app/admin/invites.py reads it.
    supabase_service_role_key: SecretStr | None = None
    # Where the invitation link returns: the frontend's accept-invite page (https, no query).
    invite_redirect_url: str | None = None

    @field_validator("auth_jwt_algorithms", mode="before")
    @classmethod
    def _check_algorithms(cls, value: object) -> object:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        if not isinstance(value, str):
            raise ValueError("auth_jwt_algorithms must be a comma-separated string")
        names = [name.strip() for name in value.split(",")]
        if not names or any(name not in ("ES256", "RS256") for name in names):
            raise ValueError("auth_jwt_algorithms may only list ES256 and RS256")
        return ",".join(dict.fromkeys(names))

    @field_validator(
        "supabase_url",
        "auth_jwt_issuer",
        "supabase_service_role_key",
        "invite_redirect_url",
        mode="before",
    )
    @classmethod
    def _blank_url_is_unset(cls, value: object) -> object:
        # An empty ``SUPABASE_URL=`` line means "not configured", never an empty issuer.
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("auth_jwt_audience")
    @classmethod
    def _audience_not_blank(cls, value: str) -> str:
        if not value.strip() or value != value.strip():
            raise ValueError("auth_jwt_audience must be a non-blank value without padding")
        return value

    @model_validator(mode="after")
    def _forbid_wildcard_cors_outside_development(self) -> "Settings":
        if self.environment in ("staging", "production") and "*" in self.cors_origins:
            raise ValueError("Wildcard CORS origin is not allowed in staging or production")
        return self

    @model_validator(mode="after")
    def _validate_auth_urls(self) -> "Settings":
        secure_only = self.environment in ("staging", "production")
        if self.supabase_url is not None:
            self.supabase_url = _checked_https_url("supabase_url", self.supabase_url, secure_only)
        if self.auth_jwt_issuer is not None:
            self.auth_jwt_issuer = _checked_https_url(
                "auth_jwt_issuer", self.auth_jwt_issuer, secure_only
            )
        if self.invite_redirect_url is not None:
            self.invite_redirect_url = _checked_https_url(
                "invite_redirect_url", self.invite_redirect_url, secure_only
            )
        return self

    @property
    def jwt_algorithms(self) -> tuple[str, ...]:
        """The allowed signing algorithms, or an empty tuple when none is configured."""
        if self.auth_jwt_algorithms is None:
            return ()
        return tuple(self.auth_jwt_algorithms.split(","))

    @property
    def expected_issuer(self) -> str | None:
        """The issuer tokens must carry: the explicit setting, else derived from the project URL."""
        if self.auth_jwt_issuer is not None:
            return self.auth_jwt_issuer
        if self.supabase_url is not None:
            return f"{self.supabase_url}/auth/v1"
        return None


_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _checked_https_url(name: str, value: str, secure_only: bool) -> str:
    """Return ``value`` without a trailing slash, or raise ``ValueError``.

    The URL must be absolute, have a host, and carry no credentials, query or fragment. It must be
    ``https`` (plain ``http`` is accepted only for a local host outside staging and production).
    The error never repeats the value.
    """
    parts = urlsplit(value)
    try:
        host = parts.hostname
        parts.port  # noqa: B018 - raises ValueError for an invalid port
    except ValueError:
        raise ValueError(f"{name} is not a valid URL") from None
    if (
        parts.scheme not in ("https", "http")
        or not host
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
        or any(ch.isspace() for ch in value)
    ):
        raise ValueError(f"{name} must be an absolute http(s) URL with a host and no extras")
    if parts.scheme == "http" and (secure_only or host not in _LOCAL_HOSTS):
        raise ValueError(f"{name} must use https")
    return value.rstrip("/")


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
