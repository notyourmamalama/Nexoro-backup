"""The ``nexoro_app`` URL and engine: same validated pooler, same TLS, separate credentials.

No test opens a database connection; ``psycopg.connect`` is patched to fail or intercept.
"""

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.engine import Engine

import app.db.engine as engine_module
from app.db.bootstrap_config import AppRoleSettings, app_role_settings_from_mapping
from app.db.engine import FORBIDDEN_LIBPQ_ENV, create_app_engine
from app.db.errors import DatabaseConfigError
from app.db.settings import DatabaseSettings, database_settings_from_mapping
from app.db.url import build_admin_url, build_app_url
from tests.synthetic import (
    POOLER_HOST,
    TEST_APP_PASSWORD,
    TEST_DB_PASSWORD,
    TEST_REF,
    admin_url,
    assert_no_secrets,
    mapping,
    write_cert,
)


@pytest.fixture
def backend_dir(tmp_path: Path) -> Path:
    write_cert(tmp_path)
    return tmp_path


@pytest.fixture(autouse=True)
def _clean_libpq_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in FORBIDDEN_LIBPQ_ENV:
        monkeypatch.delenv(name, raising=False)


def _settings(**overrides: str) -> tuple[DatabaseSettings, AppRoleSettings]:
    values = mapping(**overrides)
    return database_settings_from_mapping(values), app_role_settings_from_mapping(values)


def _intercepted(engine: Engine) -> dict[str, Any]:
    blocked = MagicMock(side_effect=RuntimeError("blocked before network"))
    with patch("psycopg.connect", blocked):
        with pytest.raises(RuntimeError, match="blocked before network"):
            engine.connect()
        engine.dispose()
    return dict(blocked.call_args.kwargs)


def test_app_url_uses_the_pooler_username_and_validated_admin_host() -> None:
    settings, app = _settings()
    url = build_app_url(settings, app)
    admin = build_admin_url(settings)
    assert url.username == f"nexoro_app.{TEST_REF}"
    assert url.password == TEST_APP_PASSWORD
    assert (url.host, url.port, url.database) == (admin.host, admin.port, admin.database)
    assert url.host == POOLER_HOST
    assert url.drivername == admin.drivername
    assert TEST_DB_PASSWORD not in url.render_as_string(hide_password=False)
    assert_no_secrets(str(url) + repr(url))


def test_app_url_inherits_admin_url_validation() -> None:
    settings, app = _settings(DATABASE_ADMIN_URL=admin_url(host="db.example.com"))
    with pytest.raises(DatabaseConfigError, match="shared-pooler"):
        build_app_url(settings, app)


def test_app_engine_construction_does_not_connect(backend_dir: Path) -> None:
    settings, app = _settings()
    with patch("psycopg.connect", side_effect=AssertionError("connection attempted")) as connect:
        engine = create_app_engine(settings, app, backend_dir)
        assert engine.hide_parameters is True
        assert engine.echo is False
        assert_no_secrets(repr(engine) + str(engine.url))
        engine.dispose()
    connect.assert_not_called()


def test_app_engine_uses_app_credentials_and_unweakened_tls(backend_dir: Path) -> None:
    settings, app = _settings()
    kwargs = _intercepted(create_app_engine(settings, app, backend_dir))
    assert kwargs["user"] == f"nexoro_app.{TEST_REF}"
    assert kwargs["password"] == TEST_APP_PASSWORD
    assert kwargs["host"] == POOLER_HOST
    assert kwargs["sslmode"] == "verify-full"
    assert kwargs["ssl_min_protocol_version"] == "TLSv1.2"
    assert kwargs["gssencmode"] == "disable"
    assert kwargs["sslrootcert"] == str(backend_dir / "certs" / "supabase-ca.crt")
    assert kwargs.get("require_auth") == "scram-sha-256"  # L-3 Phase 2
    assert "channel_binding" not in kwargs


def test_app_engine_refuses_an_altered_scram_requirement(backend_dir: Path) -> None:
    settings, app = _settings()
    real = engine_module.connect_args

    def omitting(*args: Any, **kwargs: Any) -> dict[str, Any]:
        built = real(*args, **kwargs)
        built.pop("require_auth", None)  # models a construction path that omits the requirement
        return built

    with patch.object(engine_module, "connect_args", omitting):
        engine = create_app_engine(settings, app, backend_dir)
    with patch("psycopg.connect", side_effect=AssertionError("driver reached")) as connect:
        with pytest.raises(DatabaseConfigError, match="'require_auth' was altered"):
            engine.connect()
        engine.dispose()
    connect.assert_not_called()


def test_app_engine_requires_the_ca_certificate(tmp_path: Path) -> None:
    settings, app = _settings()
    with pytest.raises(DatabaseConfigError):
        create_app_engine(settings, app, tmp_path)


@pytest.mark.parametrize(
    "name", ["PGSSLMODE", "PGHOSTADDR", "PGOPTIONS", "PGSERVICE", "PGREQUIREAUTH"]
)
def test_libpq_environment_is_refused_at_build_and_before_connect(
    backend_dir: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    settings, app = _settings()
    monkeypatch.setenv(name, "disable")
    with pytest.raises(DatabaseConfigError, match=name):
        create_app_engine(settings, app, backend_dir)
    monkeypatch.delenv(name)
    engine = create_app_engine(settings, app, backend_dir)
    monkeypatch.setenv(name, "disable")
    with patch("psycopg.connect", side_effect=AssertionError("driver reached")) as connect:
        with pytest.raises(DatabaseConfigError, match=name):
            engine.connect()
        engine.dispose()
    connect.assert_not_called()
