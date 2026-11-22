"""DBT-T7 login budget (offline): the read-only helper's connection use, proved on a mocked driver.

The live tests (``test_engine_live.py``) need one login for the migration engine and one for the
pooled engine (a fresh checkout, then a pre-pinged re-checkout of the SAME connection). Here the
real SQLAlchemy engines run over a counting fake of ``psycopg.connect`` so that claim is a
regression test, not a hope: no network, no database.
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import Engine

from app.db.engine import (
    FORBIDDEN_LIBPQ_ENV,
    create_admin_engine,
    read_only_transaction,
)
from app.db.settings import database_settings_from_mapping
from tests.synthetic import mapping, write_cert

READ_ONLY_FLAG = "SELECT pg_catalog.current_setting('transaction_read_only')"


class _Cursor:
    def __init__(self, log: list[str]) -> None:
        self.log = log
        self.description: Any = None
        self.rowcount = -1

    def execute(self, query: str, params: Any = None) -> None:
        self.log.append(query)
        if query == READ_ONLY_FLAG:
            self.description = [("current_setting", None, None, None, None, None, None)]

    def fetchone(self) -> tuple[str, ...]:
        return ("on",)

    def fetchall(self) -> list[tuple[str, ...]]:
        return [("on",)]

    def close(self) -> None:
        pass


class _Driver:
    """A counting stand-in for ``psycopg.connect`` and its single fake connection."""

    def __init__(self) -> None:
        self.connects: list[dict[str, Any]] = []
        self.log: list[str] = []
        self.connection = MagicMock()
        self.connection.closed = False
        self.connection.cursor.side_effect = lambda *a, **k: _Cursor(self.log)

    def connect(self, *args: Any, **kwargs: Any) -> Any:
        self.connects.append(kwargs)
        return self.connection


@pytest.fixture(autouse=True)
def _clean_libpq_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in FORBIDDEN_LIBPQ_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def driver(tmp_path: Path) -> Iterator[tuple[_Driver, Path]]:
    write_cert(tmp_path)
    fake = _Driver()
    probe = create_admin_engine(database_settings_from_mapping(mapping()), tmp_path)
    with (
        patch("psycopg.connect", side_effect=fake.connect),
        patch.object(type(probe.dialect), "initialize", lambda self, connection: None),
    ):
        probe.dispose()
        yield fake, tmp_path


def _flag(engine: Engine) -> str:
    with read_only_transaction(engine) as conn:
        return str(conn.exec_driver_sql(READ_ONLY_FLAG).scalar())


def _engine(tmp_path: Path, *, for_migrations: bool) -> Engine:
    settings = database_settings_from_mapping(mapping())
    return create_admin_engine(settings, tmp_path, for_migrations=for_migrations)


def test_the_migration_engine_check_costs_exactly_one_login(
    driver: tuple[_Driver, Path],
) -> None:
    fake, backend = driver
    engine = _engine(backend, for_migrations=True)
    try:
        assert _flag(engine) == "on"
    finally:
        engine.dispose()
    assert len(fake.connects) == 1
    assert fake.log[0] == "SET TRANSACTION READ ONLY"  # the first statement of the transaction
    assert len(fake.log) == 2  # the switch and the caller's read; NullPool never pings


def test_the_pooled_engine_fresh_and_pre_pinged_checks_share_one_login(
    driver: tuple[_Driver, Path],
) -> None:
    fake, backend = driver
    engine = _engine(backend, for_migrations=False)
    try:
        assert _flag(engine) == "on"  # fresh connection
        assert _flag(engine) == "on"  # re-checked-out connection: pre-ping runs first
    finally:
        engine.dispose()
    assert len(fake.connects) == 1  # the second check reused the pooled connection
    ping = fake.log[2]  # the dialect's own liveness query (psycopg sends an empty statement)
    assert ping not in ("SET TRANSACTION READ ONLY", READ_ONLY_FLAG)
    assert fake.log == [
        "SET TRANSACTION READ ONLY",
        READ_ONLY_FLAG,
        ping,  # pre-ping on the re-used connection ...
        "SET TRANSACTION READ ONLY",  # ... always before the switch to read-only and any caller SQL
        READ_ONLY_FLAG,
    ]


def test_every_check_is_rolled_back_and_none_commits(driver: tuple[_Driver, Path]) -> None:
    fake, backend = driver
    engine = _engine(backend, for_migrations=False)
    try:
        _flag(engine)
        _flag(engine)
    finally:
        engine.dispose()
    assert fake.connection.rollback.call_count >= 2
    assert fake.connection.commit.call_count == 0


@pytest.mark.parametrize("for_migrations", [True, False])
def test_every_login_carries_strict_tls_and_scram(
    driver: tuple[_Driver, Path], for_migrations: bool
) -> None:
    fake, backend = driver
    engine = _engine(backend, for_migrations=for_migrations)
    try:
        _flag(engine)
    finally:
        engine.dispose()
    [kwargs] = fake.connects
    assert kwargs["sslmode"] == "verify-full" and kwargs["require_auth"] == "scram-sha-256"
    assert kwargs["ssl_min_protocol_version"] == "TLSv1.2" and kwargs["gssencmode"] == "disable"
    assert kwargs["sslrootcert"]


def test_the_two_live_tests_together_need_two_logins(driver: tuple[_Driver, Path]) -> None:
    """Exactly what ``test_engine_live.py`` does: migration engine once, pooled engine twice."""
    fake, backend = driver
    migration = _engine(backend, for_migrations=True)
    pooled = _engine(backend, for_migrations=False)
    try:
        _flag(migration)
        _flag(pooled)
        _flag(pooled)
    finally:
        migration.dispose()
        pooled.dispose()
    assert len(fake.connects) == 2
