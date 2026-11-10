"""Security review M2 and fixture gating, plus an end-to-end --run-db refusal.

- ``db`` tests are detected by the marker only, never by keyword/name matching.
- ``test_database_settings`` cannot be used without both the ``db`` marker and ``--run-db``.
- ``pytest --run-db`` refuses (usage error) when the guard fails; proven end-to-end in a copy of the
  backend that has no env files. No database is contacted.
"""

import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

import tests.conftest as suite_conftest
from app.core.env_files import BACKEND_DIR
from app.db.errors import TestIsolationError


def _item(marked: bool, keywords: dict[str, Any] | None = None) -> MagicMock:
    item = MagicMock()
    item.get_closest_marker.return_value = object() if marked else None
    item.keywords = keywords or {}
    return item


def _config(run_db: bool) -> Any:
    return SimpleNamespace(getoption=lambda name: run_db if name == "--run-db" else None)


def test_only_marked_items_are_skipped() -> None:
    marked = _item(True)
    unmarked_in_db_folder = _item(False, keywords={"db": 1})  # e.g. a package named 'db'
    suite_conftest.pytest_collection_modifyitems(_config(False), [marked, unmarked_in_db_folder])
    marked.add_marker.assert_called_once()
    unmarked_in_db_folder.add_marker.assert_not_called()


def test_run_db_turns_a_guard_refusal_into_a_usage_error() -> None:
    with (
        patch.object(suite_conftest, "require_test_database", side_effect=TestIsolationError("no")),
        pytest.raises(pytest.UsageError, match="no"),
    ):
        suite_conftest.pytest_collection_modifyitems(_config(True), [_item(True)])


def _request(marked: bool, run_db: bool) -> Any:
    node = SimpleNamespace(get_closest_marker=lambda name: object() if marked else None)
    return SimpleNamespace(node=node, config=_config(run_db))


@pytest.mark.parametrize(("marked", "run_db"), [(False, False), (False, True), (True, False)])
def test_database_settings_fixture_refuses_without_marker_and_run_db(
    marked: bool, run_db: bool
) -> None:
    fixture = suite_conftest.test_database_settings.__wrapped__  # type: ignore[attr-defined]
    with (
        patch.object(suite_conftest, "require_test_database") as guard,
        pytest.raises(pytest.fail.Exception),
    ):
        fixture(_request(marked, run_db))
    guard.assert_not_called()  # the real env files are never read


def test_run_db_refuses_end_to_end_without_env_test(tmp_path: Path) -> None:
    """Copy app/ and the test harness into an empty folder (no env files) and run --run-db."""
    for name in ("app", "tests"):
        shutil.copytree(
            BACKEND_DIR / name,
            tmp_path / name,
            ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"),
        )
    (tmp_path / "pyproject.toml").write_text(
        "[tool.pytest.ini_options]\ntestpaths = ['tests']\n", encoding="utf-8"
    )
    assert not any(tmp_path.glob(".env*"))
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--run-db", "-q", "-p", "no:cacheprovider", "--co"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=300,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 4, output[-500:]  # pytest exit code 4 = usage error
    assert "Database tests refused: backend/.env.test is missing" in output
