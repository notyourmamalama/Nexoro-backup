# ruff: noqa: E501
"""The production API composition root (offline): what it builds, that liveness and readiness are
separate, that every misconfiguration stops startup without echoing a secret. The same root is
exercised against a real PostgreSQL in ``test_pg_integration.py``."""

import base64
import json
import logging
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

import app.production_app as production
from app.agents.postgres import PostgresAgentRepository
from app.api.deps import get_token_verifier
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.core.security.signature import build_token_verifier as real_verifier
from app.db.wiring import KEY_ID_VARIABLE, KEY_VARIABLE
from app.execution.runtime import NotReadyError
from app.llm.config import KEY_VARIABLES_VARIABLE, ROUTES_VARIABLE
from app.production_app import StartupRefusedError, create_production_app
from tests.jwt_support import ScriptedSource, ec_key, jwk_ec, jwks

SECRET = "sk-super-secret-value"
PASSWORD = "Zx9-Qw8-Er7-Ty6-Ui5-Op4-As3-Df2-Gh1-Jk0-Lm9-Nb8"
KEY = base64.urlsafe_b64encode(bytes(range(64))).decode()


def api_env(**overrides: str) -> dict[str, str]:
    base = {
        "ENVIRONMENT": "staging",
        "SUPABASE_PROJECT_REF": "abcdefgh",
        "DATABASE_ADMIN_URL": "postgresql://x:y@db.example/postgres",
        "NEXORO_APP_DB_PASSWORD": PASSWORD,
        KEY_ID_VARIABLE: "api-1",
        KEY_VARIABLE: KEY,
    }
    return {**base, **overrides}


def _closed_engine(port: int = 5432) -> Any:
    return create_engine(
        f"postgresql+psycopg://nexoro_app:x@127.0.0.1:{port}/none",
        connect_args={"connect_timeout": 1},
    )


@pytest.fixture
def key_set() -> ScriptedSource:
    """The issuer's signing keys, scripted: readiness probes them, and no test may reach the network."""
    return ScriptedSource(jwks(jwk_ec(ec_key("ready"), "k1")))


@pytest.fixture
def process(monkeypatch: pytest.MonkeyPatch, key_set: ScriptedSource) -> pytest.MonkeyPatch:
    """The process environment ``Settings`` reads, plus a local engine that never connects, and a
    scripted key set in place of the issuer's real one."""
    monkeypatch.setattr(
        production, "build_token_verifier", lambda settings: real_verifier(settings, source=key_set)
    )
    for name, value in (
        ("ENVIRONMENT", "staging"),
        ("SUPABASE_URL", "https://abcdefgh.supabase.co"),
        ("AUTH_JWT_ALGORITHMS", "ES256"),
    ):
        monkeypatch.setenv(name, value)
    for name in ("AUTH_JWT_ISSUER", "CORS_ORIGINS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(production, "create_app_engine", lambda *a, **k: _closed_engine())
    return monkeypatch


def test_it_builds_the_real_application_from_postgres_parts_and_connects_to_nothing(
    process: pytest.MonkeyPatch,
) -> None:
    process.setenv("ENVIRONMENT", "production")
    app = create_production_app(api_env(ENVIRONMENT="production"))
    state = app.state
    assert isinstance(state.agent_repository, PostgresAgentRepository)
    assert type(state.directories.users).__name__ == "PostgresUserDirectory"
    for name in (
        "skill",
        "memory",
        "task",
        "connector",
        "evaluation",
        "knowledge",
        "handover",
        "usage",
        "sandbox",
    ):
        assert type(getattr(state, f"{name}_repository")).__name__.startswith("Postgres"), name
    assert (
        app.docs_url is None and app.openapi_url is None
    )  # no interactive docs outside development
    assert get_token_verifier in app.dependency_overrides  # the verifier built from THESE settings


def test_liveness_and_readiness_have_different_jobs(process: pytest.MonkeyPatch) -> None:
    client = TestClient(create_production_app(api_env()))
    assert client.get("/health").status_code == 200  # alive although the database is unreachable
    response = client.get("/ready")
    assert (response.status_code, response.json()) == (
        503,
        {"status": "not_ready", "checks": {"database": False, "auth": True}},
    )
    assert "127.0.0.1" not in response.text and "nexoro_app" not in response.text


def test_readiness_auth_means_the_issuers_signing_keys_can_be_had_not_just_configured(
    process: pytest.MonkeyPatch, key_set: ScriptedSource
) -> None:
    app = create_production_app(api_env())
    auth = app.state.readiness["auth"]
    auth()  # the scripted key set is reachable and valid: ready
    assert key_set.fetches == 1
    auth()
    assert key_set.fetches == 1  # the cache answers; a probe never refetches on every call


def test_readiness_auth_fails_when_the_key_set_is_unreachable_and_shows_no_reason(
    process: pytest.MonkeyPatch,
) -> None:
    down = ScriptedSource(InfrastructureUnavailableError(InfrastructureReason.JWKS_UNREACHABLE))
    process.setattr(
        production, "build_token_verifier", lambda settings: real_verifier(settings, source=down)
    )
    client = TestClient(create_production_app(api_env()))
    response = client.get("/ready")
    assert (
        response.json()["checks"]["auth"] is False
    )  # a wrong SUPABASE_URL no longer reads as ready
    assert "supabase.co" not in response.text and "jwks" not in response.text.lower()
    with pytest.raises(NotReadyError):
        client.app.state.readiness["auth"]()  # type: ignore[attr-defined]


def test_the_existing_authentication_still_guards_every_client_route(
    process: pytest.MonkeyPatch,
) -> None:
    client = TestClient(create_production_app(api_env()))
    url = f"/api/v1/client/tenants/{uuid4()}/me"
    assert client.get(url).status_code == 401  # no token
    refused = client.get(url, headers={"Authorization": "Bearer not.a.jwt"})
    assert refused.status_code == 401 and "not.a.jwt" not in refused.text  # a configured verifier
    assert client.get(f"/api/v1/client/tenants/{uuid4()}/agents").status_code == 401


def test_model_readiness_is_registered_only_when_model_routes_are_configured_here(
    process: pytest.MonkeyPatch,
) -> None:
    routes = json.dumps({"nano": [{"provider": "anthropic", "model": "m", "tier": "nano"}]})
    keys = json.dumps({"anthropic": "ANTHROPIC_API_KEY"})
    with_models = api_env(
        **{ROUTES_VARIABLE: routes, KEY_VARIABLES_VARIABLE: keys, "ANTHROPIC_API_KEY": SECRET}
    )
    assert set(create_production_app(with_models).state.readiness) == {
        "database",
        "auth",
        "model_config",
        "model_keys",
    }
    assert set(create_production_app(api_env()).state.readiness) == {"database", "auth"}
    no_key = TestClient(create_production_app({**with_models, "ANTHROPIC_API_KEY": ""}))
    response = no_key.get("/ready")
    assert response.json()["checks"]["model_keys"] is False and SECRET not in response.text


@pytest.mark.parametrize(
    ("label", "env_change", "process_change"),
    [
        ("development", {"ENVIRONMENT": "development"}, {}),
        ("environment mismatch", {}, {"ENVIRONMENT": "production"}),
        ("no principal key", {KEY_VARIABLE: "", KEY_ID_VARIABLE: ""}, {}),
        ("half a principal key", {KEY_VARIABLE: ""}, {}),
        ("bad principal key", {KEY_VARIABLE: "not base64 " + SECRET}, {}),
        ("no verifier algorithms", {}, {"AUTH_JWT_ALGORITHMS": ""}),
        ("no issuer", {}, {"SUPABASE_URL": ""}),
        ("short app password", {"NEXORO_APP_DB_PASSWORD": SECRET[:8]}, {}),
        ("no app password", {"NEXORO_APP_DB_PASSWORD": ""}, {}),
        ("bad database url", {"DATABASE_ADMIN_URL": ""}, {}),
        ("bad model routes", {ROUTES_VARIABLE: "{ " + SECRET}, {}),
        (
            "unsupported provider",
            {
                ROUTES_VARIABLE: json.dumps(
                    {"n": [{"provider": SECRET, "model": "m", "tier": "nano"}]}
                ),
                KEY_VARIABLES_VARIABLE: "{}",
            },
            {},
        ),
    ],
)
def test_every_misconfiguration_stops_startup_without_echoing_a_secret(
    label: str,
    env_change: dict[str, str],
    process_change: dict[str, str],
    process: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    for name, value in process_change.items():
        process.setenv(name, value)
    caplog.set_level(logging.DEBUG)
    with pytest.raises(StartupRefusedError) as refused:
        create_production_app(api_env(**env_change))
    shown = str(refused.value) + caplog.text + repr(refused.value.__cause__)
    assert SECRET not in shown and PASSWORD not in shown and KEY not in shown, label
    assert refused.value.__cause__ is None  # the original exception (and its message) is dropped


def test_the_transaction_pooler_is_refused(process: pytest.MonkeyPatch) -> None:
    process.setattr(production, "create_app_engine", lambda *a, **k: _closed_engine(6543))
    with pytest.raises(StartupRefusedError, match="transaction pooler"):
        create_production_app(api_env())


def test_an_unexpected_failure_is_reduced_to_its_type_and_the_engine_is_released(
    process: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    disposed: list[bool] = []
    engine = _closed_engine()
    process.setattr(engine, "dispose", lambda *a, **k: disposed.append(True))
    process.setattr(production, "create_app_engine", lambda *a, **k: engine)

    def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("password=" + SECRET)

    process.setattr(production, "build_directories", boom)
    caplog.set_level(logging.DEBUG)
    with pytest.raises(StartupRefusedError) as refused:
        create_production_app(api_env())
    assert "RuntimeError" in str(refused.value) and SECRET not in str(refused.value) + caplog.text
    assert disposed == [True]


def test_the_screen_view_is_on_only_when_it_is_set_up(process: pytest.MonkeyPatch) -> None:
    from app.sandbox.screen_view import KEY_VARIABLE as VIEW_KEY
    from app.sandbox.screen_view import URL_VARIABLE

    assert create_production_app(api_env()).state.screen_client is None
    both = {VIEW_KEY: "ab" * 32, URL_VARIABLE: "http://worker:8090"}
    assert create_production_app(api_env(**both)).state.screen_client is not None
    with pytest.raises(StartupRefusedError) as refused:
        create_production_app(api_env(**{VIEW_KEY: "ab" * 32}))
    assert URL_VARIABLE in str(refused.value) and "abab" not in str(refused.value)
