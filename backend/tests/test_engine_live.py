"""LIVE (marker ``db``): the engine's read-only helper against nexoro-test (review finding M-2).

Skipped unless ``--run-db`` is given; running it requires separate director authorization. The
guarded ``test_database_settings`` fixture (Part C guard) provides nexoro-test settings only.

``app.db.engine.read_only_transaction`` is the read-only path used by ``bootstrap verify`` and,
later, by the application. These tests are **non-mutating**: inside the helper they only read
``transaction_read_only`` and require ``on``. No statement here attempts any change.

- migration engine (``for_migrations=True``, NullPool): the path ``bootstrap verify`` uses;
- pooled engine: two consecutive transactions, so the second checkout runs SQLAlchemy's
  ``pool_pre_ping`` before ``SET TRANSACTION READ ONLY`` (the ordering the helper documents).
"""

import pytest
from sqlalchemy import Engine

from app.db.engine import create_admin_engine, read_only_transaction
from app.db.settings import DatabaseSettings

pytestmark = pytest.mark.db

READ_ONLY_FLAG = "SELECT pg_catalog.current_setting('transaction_read_only')"


def _read_only_flag(engine: Engine) -> str:
    with read_only_transaction(engine) as conn:
        return str(conn.exec_driver_sql(READ_ONLY_FLAG).scalar())


def test_live_migration_engine_read_only_helper(test_database_settings: DatabaseSettings) -> None:
    engine = create_admin_engine(test_database_settings, for_migrations=True)
    try:
        assert _read_only_flag(engine) == "on"
    finally:
        engine.dispose()


def test_live_pooled_engine_read_only_helper_after_pre_ping(
    test_database_settings: DatabaseSettings,
) -> None:
    engine = create_admin_engine(test_database_settings)
    try:
        assert _read_only_flag(engine) == "on"  # fresh connection
        assert _read_only_flag(engine) == "on"  # pooled connection: pre-ping ran first
    finally:
        engine.dispose()
