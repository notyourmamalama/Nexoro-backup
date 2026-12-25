"""The bootstrap through the real SQLAlchemy -> psycopg call path, offline.

``psycopg.connect`` returns a fake connection whose cursor applies psycopg's own query conversion
(the step a real ``psycopg.Cursor`` performs before sending), so this proves what the tool would
hand to the server: parameterless statements are never placeholder-parsed, and the verifier is
sent only as the separate value of ``$1``. Logs at DEBUG and exceptions are checked for secrets.
"""

import logging
import traceback
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import psycopg
import pytest
from psycopg._queries import PostgresQuery  # psycopg's own query conversion (internal API)
from psycopg.adapt import Transformer
from pydantic import SecretStr
from sqlalchemy.engine import Connection

from app.db.bootstrap import BootstrapError, _run_in_transaction, execute_statements
from app.db.bootstrap_config import bootstrap_config_from_mapping
from app.db.bootstrap_sql import APP_LOGIN_SETTER_FN, Statement, render_bootstrap
from app.db.engine import FORBIDDEN_LIBPQ_ENV, connect_args, create_admin_engine
from app.db.scram import scram_sha256_verifier
from app.db.settings import database_settings_from_mapping
from tests.synthetic import TEST_APP_PASSWORD, assert_no_secrets, mapping, write_cert

_MISSING = object()
SETTER_PREFIX = f"SELECT {APP_LOGIN_SETTER_FN}"
LOGGERS = ("sqlalchemy", "sqlalchemy.engine", "sqlalchemy.pool", "psycopg")


class _RecordingCursor:
    description = None
    rowcount = -1

    def __init__(self, harness: "_Harness") -> None:
        self.h = harness

    def execute(self, query: str, params: Any = _MISSING) -> None:
        converted = PostgresQuery(Transformer())
        converted.convert(query, None if params is _MISSING else params)  # may raise like psycopg
        self.h.calls.append((query, params, converted.query))
        if self.h.fail_mode and query.startswith(SETTER_PREFIX):
            value = params[0]
            if self.h.fail_mode == "error":
                # An ordinary server error. Worst case: the driver text contains the value.
                raise psycopg.errors.InsufficientPrivilege(f"denied; value was {value}")
            # A connection-ending error raised while the internal ALTER ROLE runs: libpq's message
            # carries the server CONTEXT, i.e. the dynamic statement with the verifier.
            self.h.fake.broken = True
            raise psycopg.OperationalError(
                "terminating connection due to administrator command\n"
                f"CONTEXT:  SQL statement \"ALTER ROLE nexoro_app PASSWORD '{value}'\""
            )

    def fetchall(self) -> list[object]:
        return []

    def close(self) -> None:
        pass


class _Harness:
    def __init__(self, fail_mode: str | None = None) -> None:
        self.fail_mode = fail_mode
        self.calls: list[tuple[str, Any, bytes]] = []
        self.fake = MagicMock()
        self.fake.closed = False
        self.fake.broken = False
        self.fake.cursor.side_effect = lambda *a, **k: _RecordingCursor(self)
        self.verifier: SecretStr = scram_sha256_verifier(TEST_APP_PASSWORD)
        self.statements: list[Statement] = render_bootstrap(
            bootstrap_config_from_mapping({"NEXORO_APP_CONNECTION_LIMIT": "7"}), self.verifier
        )

    def run(self, backend_dir: Path, body: Callable[[Any], None]) -> BootstrapError | None:
        engine = create_admin_engine(database_settings_from_mapping(mapping()), backend_dir)
        with (
            patch("psycopg.connect", return_value=self.fake),
            patch.object(type(engine.dialect), "initialize", lambda self, connection: None),
        ):
            try:
                body(engine)
            except BootstrapError as exc:
                return exc
            finally:
                engine.dispose()
        return None


def _direct(h: _Harness) -> Callable[[Any], None]:
    def body(engine: Any) -> None:
        with engine.connect() as conn, conn.begin():
            execute_statements(conn, h.statements)

    return body


def _through_tool(h: _Harness) -> Callable[[Any], None]:
    def no_precheck(conn: Connection) -> None:
        pass

    return lambda engine: _run_in_transaction(engine, no_precheck, h.statements)


@pytest.fixture(autouse=True)
def _clean_libpq_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in FORBIDDEN_LIBPQ_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _hook_gate_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    """This file tests the driver path of the statements (logs, disconnect text) over a mocked
    driver connection that cannot answer catalog queries; the gate is tested in test_hook_gate."""
    monkeypatch.setattr("app.db.bootstrap.hook_gate_refusal", lambda conn, env="test": None)


@pytest.fixture
def backend_dir(tmp_path: Path) -> Path:
    write_cert(tmp_path)
    return tmp_path


@pytest.fixture
def verbose(caplog: pytest.LogCaptureFixture) -> Iterator[pytest.LogCaptureFixture]:
    """Worst-case logging configuration: root and every driver logger at DEBUG."""
    caplog.set_level(logging.DEBUG)
    for name in LOGGERS:
        caplog.set_level(logging.DEBUG, logger=name)
    yield caplog


def test_every_statement_reaches_the_driver_in_its_safe_form(
    backend_dir: Path, verbose: pytest.LogCaptureFixture
) -> None:
    h = _Harness()
    assert h.run(backend_dir, _direct(h)) is None
    verifier = h.verifier.get_secret_value()
    assert len(h.calls) == len(h.statements)
    for query, params, sent in h.calls:
        if query.startswith(SETTER_PREFIX):
            assert params == (verifier,)
            assert sent == b"SELECT pg_temp.nexoro_set_app_password($1)"
        else:
            assert params is _MISSING, query  # no_parameters: never placeholder-parsed
            assert sent == query.encode()
        assert verifier.encode() not in sent
        assert TEST_APP_PASSWORD.encode() not in sent
    assert "SQL parameters hidden" in verbose.text  # statement logging was live
    assert verifier not in verbose.text
    assert_no_secrets(verbose.text)


def test_ordinary_driver_failure_exposes_nothing(
    backend_dir: Path, verbose: pytest.LogCaptureFixture
) -> None:
    h = _Harness(fail_mode="error")
    error = h.run(backend_dir, _direct(h))
    assert error is not None
    assert "sqlstate=42501" in str(error)
    assert error.__cause__ is None and error.__context__ is None
    verifier = h.verifier.get_secret_value()
    text = str(error) + repr(error) + "".join(traceback.format_exception(error))
    for output in (text, verbose.text):
        assert verifier not in output
        assert "value was" not in output
        assert_no_secrets(output)


def test_disconnect_text_would_reach_sqlalchemy_logs_without_the_guard(
    backend_dir: Path, verbose: pytest.LogCaptureFixture
) -> None:
    """Characterises the channel: disconnect text is logged at INFO despite hide_parameters."""
    h = _Harness(fail_mode="disconnect")
    error = h.run(backend_dir, _direct(h))
    assert error is not None
    assert "Invalidate connection" in verbose.text
    assert h.verifier.get_secret_value() in verbose.text


def test_bootstrap_tool_keeps_disconnect_text_out_of_logs_and_errors(
    backend_dir: Path, verbose: pytest.LogCaptureFixture
) -> None:
    h = _Harness(fail_mode="disconnect")
    error = h.run(backend_dir, _through_tool(h))
    assert error is not None
    verifier = h.verifier.get_secret_value()
    text = str(error) + repr(error) + "".join(traceback.format_exception(error))
    for output in (text, verbose.text):
        assert verifier not in output
        assert "CONTEXT" not in output
        assert_no_secrets(output)
    assert error.__cause__ is None and error.__context__ is None
    # Logger levels are restored afterwards.
    for name in LOGGERS:
        assert logging.getLogger(name).level == logging.DEBUG


def test_engine_uses_server_side_binding(backend_dir: Path) -> None:
    """psycopg binds server-side unless a ClientCursor is configured; none ever is."""
    args = connect_args(database_settings_from_mapping(mapping()), backend_dir)
    assert "cursor_factory" not in args
    assert not any("ClientCursor" in repr(v) for v in args.values())
