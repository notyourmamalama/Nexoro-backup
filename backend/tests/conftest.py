"""Test-suite configuration.

- The API's own settings must never read ``backend/.env`` during tests: dotenv loading is disabled
  here, before any test module imports the app.
- Database tests carry the ``db`` marker. They are skipped by default and run only with
  ``--run-db``, in which case the Part C guard (``require_test_database``) must pass first or the
  session stops.
- Stage 1.1 contains no database tests; the guard itself is unit-tested with synthetic files.
"""

import os

os.environ["NEXORO_DISABLE_DOTENV"] = "1"

import pytest  # noqa: E402

from app.db.errors import TestIsolationError  # noqa: E402
from app.db.guard import require_test_database  # noqa: E402
from app.db.settings import DatabaseSettings  # noqa: E402


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-db",
        action="store_true",
        default=False,
        help="Run database tests against nexoro-test (requires backend/.env.test; guarded).",
    )


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "db: needs the isolated nexoro-test database (run with --run-db)"
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption("--run-db"):
        try:
            require_test_database()
        except TestIsolationError as exc:
            raise pytest.UsageError(str(exc)) from None
        return
    skip_db = pytest.mark.skip(reason="database test: run with --run-db")
    for item in items:
        # The marker only; never keyword matching (a folder or module named "db" must not count).
        if item.get_closest_marker("db") is not None:
            item.add_marker(skip_db)


@pytest.fixture
def test_database_settings(request: pytest.FixtureRequest) -> DatabaseSettings:
    """Guarded settings for the isolated test project.

    Usable only by tests marked ``db`` **and** only when ``--run-db`` was given; anything else fails
    loudly instead of reading the real env files.
    """
    if request.node.get_closest_marker("db") is None:
        pytest.fail("test_database_settings may only be used by tests marked @pytest.mark.db")
    if not request.config.getoption("--run-db"):
        pytest.fail("test_database_settings requires --run-db")
    return require_test_database()
