"""Gates 7-8 plus security-review fixes: lazy engine, TLS verify-full that cannot be weakened, CA
parsing, libpq environment refusal, migration engine reuse, read-only helper, and log/exception
redaction.

No test opens a database connection. ``psycopg.connect`` is patched so any connection attempt either
fails the test, is intercepted before reaching the network, or returns a fake DBAPI object.
"""

import logging
import traceback
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import psycopg
import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool, QueuePool

import app.db.engine as engine_module
from app.db.engine import (
    FORBIDDEN_LIBPQ_ENV,
    MIN_TLS_VERSION,
    REQUIRED_AUTH,
    TLS_MODE,
    check_libpq_environment,
    create_admin_engine,
    engine_options,
    make_session_factory,
    read_only_transaction,
)
from app.db.errors import DatabaseConfigError
from app.db.settings import DatabaseSettings, database_settings_from_mapping
from tests.synthetic import (
    FAKE_PEM,
    SYNTHETIC_NOT_CA_PEM,
    TEST_DB_PASSWORD,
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


def _settings(**overrides: str) -> DatabaseSettings:
    return database_settings_from_mapping(mapping(**overrides))


# ---- laziness ----


def test_engine_construction_does_not_connect(backend_dir: Path) -> None:
    with patch("psycopg.connect", side_effect=AssertionError("connection attempted")) as connect:
        engine = create_admin_engine(_settings(), backend_dir)
        assert isinstance(engine.pool, QueuePool)
        assert engine.pool.checkedout() == 0
        factory = make_session_factory(engine)
        session = factory()  # sessions are lazy too
        session.close()
        engine.dispose()
    connect.assert_not_called()


def test_importing_db_modules_does_not_connect() -> None:
    import importlib

    import app.db.engine as engine_module
    import app.db.guard as guard_module

    with patch("psycopg.connect", side_effect=AssertionError("connection attempted")) as connect:
        importlib.reload(engine_module)
        importlib.reload(guard_module)
    connect.assert_not_called()


# ---- engine options and TLS ----


def test_engine_options_are_safe_and_conservative(backend_dir: Path) -> None:
    opts = engine_options(_settings(), backend_dir)
    assert opts["echo"] is False
    assert opts["hide_parameters"] is True
    assert opts["pool_pre_ping"] is True
    assert (opts["pool_size"], opts["max_overflow"]) == (2, 2)
    args = opts["connect_args"]
    assert args["sslmode"] == TLS_MODE == "verify-full"
    assert args["ssl_min_protocol_version"] == MIN_TLS_VERSION == "TLSv1.2"
    assert args.get("gssencmode") == "disable"
    assert args["sslrootcert"] == str(backend_dir / "certs" / "supabase-ca.crt")
    assert args.get("require_auth") == REQUIRED_AUTH == "scram-sha-256"  # L-3 Phase 2
    assert "channel_binding" not in args  # left at libpq's default (prefer); unsupported (A2)


def test_pool_settings_are_configurable(backend_dir: Path) -> None:
    opts = engine_options(_settings(DATABASE_POOL_SIZE="4", DATABASE_MAX_OVERFLOW="0"), backend_dir)
    assert (opts["pool_size"], opts["max_overflow"]) == (4, 0)


def test_engine_object_has_safe_flags_and_masked_repr(backend_dir: Path) -> None:
    engine = create_admin_engine(_settings(), backend_dir)
    assert engine.hide_parameters is True
    assert engine.echo is False
    assert engine.dialect.driver == "psycopg"
    assert_no_secrets(repr(engine) + str(engine.url))
    engine.dispose()


def _intercepted_connect_kwargs(engine: Engine) -> dict[str, Any]:
    blocked = MagicMock(side_effect=RuntimeError("blocked before network"))
    with patch("psycopg.connect", blocked):
        with pytest.raises(RuntimeError, match="blocked before network"):
            engine.connect()
        engine.dispose()
    return dict(blocked.call_args.kwargs)


def test_tls_settings_reach_the_driver(backend_dir: Path) -> None:
    kwargs = _intercepted_connect_kwargs(create_admin_engine(_settings(), backend_dir))
    assert kwargs["sslmode"] == "verify-full"
    assert kwargs["ssl_min_protocol_version"] == "TLSv1.2"
    assert kwargs["gssencmode"] == "disable"
    assert kwargs["sslrootcert"] == str(backend_dir / "certs" / "supabase-ca.crt")
    assert kwargs["password"] == TEST_DB_PASSWORD  # decoded password handed only to the driver
    assert kwargs.get("require_auth") == "scram-sha-256"
    assert "channel_binding" not in kwargs


def test_migration_engine_reuses_the_factory_with_identical_tls(backend_dir: Path) -> None:
    engine = create_admin_engine(_settings(), backend_dir, for_migrations=True)
    assert isinstance(engine.pool, NullPool)
    assert engine.hide_parameters is True and engine.echo is False
    kwargs = _intercepted_connect_kwargs(engine)
    assert kwargs["sslmode"] == "verify-full"
    assert kwargs["gssencmode"] == "disable"
    assert kwargs["ssl_min_protocol_version"] == "TLSv1.2"
    assert kwargs.get("require_auth") == "scram-sha-256"
    assert "channel_binding" not in kwargs


# ---- L-3 Phase 2: SCRAM-SHA-256 cannot be omitted or altered before the driver is reached ----


@pytest.mark.parametrize("for_migrations", [False, True], ids=["pooled", "migrations"])
@pytest.mark.parametrize(
    "tamper",
    [
        lambda p: p.pop("require_auth", None),
        lambda p: p.update(require_auth="password"),
        lambda p: p.update(require_auth="scram-sha-256,md5"),
        lambda p: p.update(require_auth="none"),
        lambda p: p.update(require_auth="!password"),
    ],
    ids=["removed", "password", "scram-or-md5", "none", "negated"],
)
def test_altered_require_auth_is_refused_before_the_driver(
    backend_dir: Path, for_migrations: bool, tamper: Any
) -> None:
    real = engine_module.connect_args

    def omitting(*args: Any, **kwargs: Any) -> dict[str, Any]:
        built = real(*args, **kwargs)
        tamper(built)  # models a construction path that drops or weakens the requirement
        return built

    with patch.object(engine_module, "connect_args", omitting):
        engine = create_admin_engine(_settings(), backend_dir, for_migrations=for_migrations)
    with patch("psycopg.connect", side_effect=AssertionError("driver reached")) as connect:
        with pytest.raises(DatabaseConfigError, match="'require_auth' was altered") as info:
            engine.connect()
        engine.dispose()
    connect.assert_not_called()
    assert_no_secrets(str(info.value))


def test_pgrequireauth_is_refused_and_pgchannelbinding_is_not() -> None:
    assert "PGREQUIREAUTH" in FORBIDDEN_LIBPQ_ENV
    assert "PGCHANNELBINDING" not in FORBIDDEN_LIBPQ_ENV  # channel binding stays at libpq default
    with pytest.raises(DatabaseConfigError, match="PGREQUIREAUTH"):
        check_libpq_environment({"PGREQUIREAUTH": "password"})
    check_libpq_environment({"PGCHANNELBINDING": "prefer"})


# ---- certificate validation (Python ssl parsing) ----


def test_missing_certificate_is_a_hard_error_not_a_downgrade(tmp_path: Path) -> None:
    with pytest.raises(
        DatabaseConfigError, match="refusing to connect without verify-full"
    ) as info:
        create_admin_engine(_settings(), tmp_path)
    assert_no_secrets(str(info.value))


@pytest.mark.parametrize("content", ["not a certificate", FAKE_PEM, ""])
def test_unparseable_certificate_is_rejected(tmp_path: Path, content: str) -> None:
    # FAKE_PEM has a valid PEM header but is not a certificate: a header check alone would pass it.
    write_cert(tmp_path, content=content)
    with pytest.raises(DatabaseConfigError, match="could not be parsed as a certificate"):
        create_admin_engine(_settings(), tmp_path)


def test_non_ca_certificate_is_rejected(tmp_path: Path) -> None:
    write_cert(tmp_path, content=SYNTHETIC_NOT_CA_PEM)
    with pytest.raises(DatabaseConfigError, match="contains no CA certificate"):
        create_admin_engine(_settings(), tmp_path)


def test_certificate_directory_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "certs" / "supabase-ca.crt").mkdir(parents=True)
    with pytest.raises(DatabaseConfigError):
        create_admin_engine(_settings(), tmp_path)


# ---- libpq environment cannot weaken TLS or reroute ----


@pytest.mark.parametrize("name", FORBIDDEN_LIBPQ_ENV)
def test_libpq_environment_variables_are_refused_at_build_time(
    backend_dir: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setenv(name, "disable" if "MODE" in name else "x")
    with patch("psycopg.connect", side_effect=AssertionError("connection attempted")) as connect:
        with pytest.raises(DatabaseConfigError, match=name):
            create_admin_engine(_settings(), backend_dir)
    connect.assert_not_called()


@pytest.mark.parametrize(
    "name", ["PGSSLMODE", "PGGSSENCMODE", "PGOPTIONS", "PGHOSTADDR", "PGREQUIREAUTH"]
)
def test_libpq_environment_set_after_build_is_refused_before_connecting(
    backend_dir: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    engine = create_admin_engine(_settings(), backend_dir)
    monkeypatch.setenv(name, "disable")
    with patch("psycopg.connect", side_effect=AssertionError("driver reached")) as connect:
        with pytest.raises(DatabaseConfigError, match=name):
            engine.connect()
        engine.dispose()
    connect.assert_not_called()


def test_harmless_environment_is_accepted() -> None:
    check_libpq_environment({"PGAPPNAME": "x", "PATH": "y"})


# ---- read-only transaction helper (mock engine; offline) ----


def _mock_engine() -> tuple[MagicMock, MagicMock, MagicMock]:
    engine, conn, trans = MagicMock(), MagicMock(), MagicMock()
    engine.connect.return_value.__enter__.return_value = conn
    conn.begin.return_value = trans
    return engine, conn, trans


def test_read_only_transaction_sets_read_only_first_and_always_rolls_back() -> None:
    engine, conn, trans = _mock_engine()
    with read_only_transaction(engine) as yielded:
        assert yielded is conn
        conn.exec_driver_sql.assert_called_once_with("SET TRANSACTION READ ONLY")
        conn.begin.assert_called_once()
        trans.rollback.assert_not_called()
    trans.rollback.assert_called_once()
    trans.commit.assert_not_called()


def test_read_only_transaction_rolls_back_on_error_and_propagates() -> None:
    engine, conn, trans = _mock_engine()
    with pytest.raises(ValueError, match="boom"), read_only_transaction(engine):
        raise ValueError("boom")
    trans.rollback.assert_called_once()
    trans.commit.assert_not_called()


def test_read_only_flag_is_the_helpers_first_statement() -> None:
    engine, conn, _ = _mock_engine()
    with read_only_transaction(engine) as c:
        c.exec_driver_sql("SELECT 1")
    first_call = conn.mock_calls[1]  # [0] is begin()
    assert first_call == (("exec_driver_sql", ("SET TRANSACTION READ ONLY",), {}))


# ---- credentials never appear in SQLAlchemy logs or exceptions ----


class _FakeCursor:
    """Minimal DBAPI cursor: pings succeed; the probe statement fails like a driver error."""

    description = None
    rowcount = -1

    def execute(self, sql: str, params: object = None) -> None:
        if "nexoro_probe" in sql:
            raise psycopg.errors.SyntaxError("synthetic driver failure")

    def fetchall(self) -> list[object]:
        return []

    def close(self) -> None:
        pass


def _capture_all_logs(caplog: pytest.LogCaptureFixture) -> None:
    for name in ("sqlalchemy", "sqlalchemy.engine", "sqlalchemy.pool", "psycopg"):
        caplog.set_level(logging.DEBUG, logger=name)


def test_bound_secret_is_hidden_in_sqlalchemy_logs_and_exceptions(
    backend_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _capture_all_logs(caplog)
    fake_conn = MagicMock()
    fake_conn.cursor.side_effect = lambda *a, **k: _FakeCursor()
    engine = create_admin_engine(_settings(), backend_dir)
    with (
        patch("psycopg.connect", return_value=fake_conn),
        patch.object(type(engine.dialect), "initialize", lambda self, connection: None),
    ):
        with engine.connect() as conn, pytest.raises(DBAPIError) as info:
            conn.exec_driver_sql("SELECT %(p)s AS nexoro_probe", {"p": TEST_DB_PASSWORD})
        engine.dispose()

    exc = info.value
    assert "SQL parameters hidden" in str(exc)
    assert any(r.name.startswith("sqlalchemy.engine") for r in caplog.records)  # logging was live
    assert_no_secrets(str(exc) + repr(exc) + "".join(traceback.format_exception(exc)))
    assert_no_secrets(caplog.text)


def test_connection_failure_does_not_leak_credentials(
    backend_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _capture_all_logs(caplog)
    failure = psycopg.OperationalError("connection to server failed: synthetic refusal")
    engine = create_admin_engine(_settings(), backend_dir)
    with patch("psycopg.connect", side_effect=failure), pytest.raises(DBAPIError) as info:
        engine.connect()
    engine.dispose()
    exc = info.value
    assert_no_secrets(str(exc) + repr(exc) + "".join(traceback.format_exception(exc)))
    assert_no_secrets(caplog.text)


def test_a_pinned_address_reaches_the_driver_and_must_be_a_literal_ip(backend_dir: Path) -> None:
    engine = create_admin_engine(
        _settings(), backend_dir, for_migrations=True, hostaddr="203.0.113.10"
    )
    kwargs = _intercepted_connect_kwargs(engine)
    assert kwargs["hostaddr"] == "203.0.113.10"
    assert kwargs["sslmode"] == "verify-full"  # the host name stays, so verify-full still checks it
    for bad in ("pooler.example.com", "999.1.1.1", ""):
        with pytest.raises(DatabaseConfigError, match="literal IP"):
            create_admin_engine(_settings(), backend_dir, for_migrations=True, hostaddr=bad)


def test_without_a_pin_no_hostaddr_is_set(backend_dir: Path) -> None:
    kwargs = _intercepted_connect_kwargs(
        create_admin_engine(_settings(), backend_dir, for_migrations=True)
    )
    assert "hostaddr" not in kwargs
