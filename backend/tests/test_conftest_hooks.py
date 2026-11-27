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


def _item(marked: bool, keywords: dict[str, Any] | None = None, marker: str = "db") -> MagicMock:
    item = MagicMock()
    # Only the NAMED marker is present: a mock that answered every name would also look "e2b_live".
    item.get_closest_marker.side_effect = lambda name: (
        object() if (marked and name == marker) else None
    )
    item.keywords = keywords or {}
    return item


def _config(run_db: bool, run_e2b_live: bool = False) -> Any:
    options = {"--run-db": run_db, "--run-e2b-live": run_e2b_live}
    return SimpleNamespace(getoption=lambda name: options.get(name))


def test_only_marked_items_are_skipped() -> None:
    marked = _item(True)
    unmarked_in_db_folder = _item(False, keywords={"db": 1})  # e.g. a package named 'db'
    suite_conftest.pytest_collection_modifyitems(_config(False), [marked, unmarked_in_db_folder])
    marked.add_marker.assert_called_once()
    unmarked_in_db_folder.add_marker.assert_not_called()


def test_live_e2b_items_are_skipped_unless_the_flag_is_given_and_never_by_the_db_rule() -> None:
    live = _item(True, marker="e2b_live")
    other = _item(False, marker="e2b_live")
    suite_conftest.pytest_collection_modifyitems(_config(False), [live, other])
    live.add_marker.assert_called_once()  # skipped: a live provider call needs the explicit flag
    other.add_marker.assert_not_called()
    flagged = _item(True, marker="e2b_live")
    suite_conftest.pytest_collection_modifyitems(_config(False, run_e2b_live=True), [flagged])
    flagged.add_marker.assert_not_called()  # with the flag it is the live gate that decides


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


# ------------------------------------------- offline tests never write the real temp folder


def _real_evidence() -> dict[str, tuple[int, int]]:
    """(size, mtime) of every live evidence file in the REAL temp folder, read only."""
    found: dict[str, tuple[int, int]] = {}
    for pattern in (
        "nexoro-live-results*.json",
        "nexoro-live-events-*.jsonl",
        "nexoro-worker-live-*.json",
    ):
        for path in Path(suite_conftest.REAL_TEMP).glob(pattern):
            stat = path.stat()
            found[path.name] = (stat.st_size, stat.st_mtime_ns)
    return found


def test_an_offline_test_gets_a_private_temp_folder_not_the_real_one() -> None:
    import tempfile

    here = Path(tempfile.gettempdir())
    assert str(here) != suite_conftest.REAL_TEMP and here.is_dir()
    assert here.name.startswith("system-temp")  # the fixture's own folder under the pytest basetemp


def test_live_marked_tests_keep_the_real_folder_and_offline_ones_are_redirected(
    tmp_path: Path,
) -> None:
    import tempfile

    real = tempfile.gettempdir
    live_item = SimpleNamespace(
        get_closest_marker=lambda name: object() if name == "e2b_live" else None
    )
    offline_item = SimpleNamespace(get_closest_marker=lambda name: None)
    with pytest.MonkeyPatch.context() as patch:
        assert suite_conftest.redirect_temp(live_item, tmp_path, patch) is False  # type: ignore[arg-type]
        assert tempfile.gettempdir is real  # untouched: live evidence keeps its real path
        assert suite_conftest.redirect_temp(offline_item, tmp_path, patch) is True  # type: ignore[arg-type]
        assert tempfile.gettempdir() == str(tmp_path)
    assert tempfile.gettempdir is real  # and the patch is undone afterwards


def test_offline_evidence_writers_cannot_overwrite_existing_live_results_or_timelines(
    tmp_path: Path,
) -> None:
    import tempfile

    from tests.live import test_e2b_browser_live as live
    from tests.live import test_e2b_worker_live as worker

    before = _real_evidence()
    private = Path(tempfile.gettempdir())
    (private / "nexoro-live-results.json").write_text(
        '{"previous": "run"}'
    )  # a stand-in for a real run's file
    results = live.Results()
    results.record("PASS", "a row", "detail")  # saves nexoro-live-results.json
    results.event("STARTED", "a check")  # appends the run's timeline
    results.save()
    archived = (
        live.archive_previous_results()
    )  # RENAMES the results file: the most dangerous writer
    worker.Journal(None, {}, [])  # creates a nexoro-worker-live file
    assert _real_evidence() == before  # the real folder: nothing created, changed or renamed
    assert (
        archived is not None and archived.parent == private
    )  # it all happened in the private folder
    assert results.events_path().parent == private and results.events_path().exists()
    assert list(private.glob("nexoro-worker-live-*.json"))
