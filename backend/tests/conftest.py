"""Test-suite configuration.

- The API's own settings must never read ``backend/.env`` during tests: dotenv loading is disabled
  here, before any test module imports the app.
- Database tests carry the ``db`` marker. They are skipped by default and run only with
  ``--run-db``, in which case the Part C guard (``require_test_database``) must pass first or the
  session stops.
- Stage 1.1 contains no database tests; the guard itself is unit-tested with synthetic files.
"""

import logging
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager

os.environ["NEXORO_DISABLE_DOTENV"] = "1"

import pytest  # noqa: E402

from app.db.errors import TestIsolationError  # noqa: E402
from app.db.guard import require_test_database  # noqa: E402
from app.db.settings import DatabaseSettings  # noqa: E402

REAL_TEMP = tempfile.gettempdir()  # captured at import, before any test patches it


@contextmanager
def logging_restored() -> Iterator[None]:
    """Undo ``alembic/env.py``'s ``fileConfig`` after an in-process Alembic command: it disables
    every logger that already exists and replaces the root handlers and levels."""

    def loggers() -> list[logging.Logger]:
        known = list(logging.Logger.manager.loggerDict.values())
        return [logging.root, *(x for x in known if isinstance(x, logging.Logger))]

    def pytests(handler: logging.Handler) -> bool:  # pytest swaps its own in and out per phase
        return type(handler).__module__.startswith("_pytest")

    before = [(x, x.disabled, x.level, x.handlers[:], x.propagate) for x in loggers()]
    try:
        yield
    finally:
        for logger, disabled, level, handlers, propagate in before:
            logger.handlers[:] = [h for h in handlers if not pytests(h)] + [
                h for h in logger.handlers if pytests(h)
            ]
            logger.setLevel(level)  # also clears the cached level checks
            logger.disabled, logger.propagate = disabled, propagate


@pytest.fixture
def restore_logging() -> Iterator[None]:
    with logging_restored():
        yield


@pytest.fixture
def screen_reviewed(monkeypatch: pytest.MonkeyPatch) -> None:
    """TEST ONLY: switch off the computer-action block, so the S4-T17 mechanics behind it (single
    use, same screen, same session) stay tested for the day a screen review exists."""
    monkeypatch.setattr("app.connectors.executor._unreviewable", lambda tool_id: False)


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-db",
        action="store_true",
        default=False,
        help="Run database tests against nexoro-test (requires backend/.env.test; guarded).",
    )
    parser.addoption(
        "--run-e2b-live",
        action="store_true",
        default=False,
        help="Run the LIVE E2B validation (real provider calls; needs the live gate too).",
    )


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "db: needs the isolated nexoro-test database (run with --run-db)"
    )
    config.addinivalue_line(
        "markers",
        "pgreal: runs against a disposable real PostgreSQL (needs NEXORO_IT_PG_BIN; else skipped)",
    )
    config.addinivalue_line(
        "markers",
        "registry: migration-registry group, run when REVISIONS or registration changes "
        "(python tools/registry_check.py)",
    )
    config.addinivalue_line(
        "markers",
        "e2b_live: real E2B provider calls; skipped unless --run-e2b-live and the live gate pass",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if not config.getoption("--run-e2b-live"):  # live provider calls need an explicit flag, always
        skip_live = pytest.mark.skip(
            reason="live E2B test: run with --run-e2b-live (and the live gate)"
        )
        for item in items:
            if item.get_closest_marker("e2b_live") is not None:
                item.add_marker(skip_live)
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


class OfflineE2BCall(BaseException):  # noqa: N818 - not an Exception: no SDK ``except Exception`` can swallow it
    """An offline test reached for the real E2B service."""


@pytest.fixture(autouse=True)
def no_real_e2b_in_offline_tests(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An offline test can never reach E2B: every place the SDK builds its API client raises
    ``OfflineE2BCall``. Tests marked ``e2b_live`` (skipped without the flag) are the exception."""
    if request.node.get_closest_marker("e2b_live") is not None:
        return
    try:
        import e2b  # noqa: F401
        import e2b.sandbox_sync.sandbox_api  # noqa: F401
        import e2b.template_sync.main  # noqa: F401
    except ImportError:  # the SDK is optional for most suites
        return
    import sys

    def blocked(*args: object, **kwargs: object) -> None:
        raise OfflineE2BCall("an offline test tried to call E2B (the SDK built an API client)")

    for name, module in list(sys.modules.items()):
        if name.startswith("e2b.") and hasattr(module, "get_api_client"):
            monkeypatch.setattr(module, "get_api_client", blocked)


def redirect_temp(node: pytest.Item, folder: object, monkeypatch: pytest.MonkeyPatch) -> bool:
    """Point ``tempfile.gettempdir()`` at ``folder`` for one test, unless it is a live E2B
    test (those write the real evidence files). Returns whether it redirected."""
    if node.get_closest_marker("e2b_live") is not None:
        return False
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(folder))
    return True


@pytest.fixture(autouse=True)
def offline_tests_never_write_the_real_temp_folder(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Live evidence (results, events and worker files) lives in the real temp folder.
    An offline test that wrote there overwrote a real run's evidence once, so every
    offline test gets a private temp folder. A test may still patch gettempdir itself."""
    redirect_temp(request.node, tmp_path_factory.mktemp("system-temp"), monkeypatch)
