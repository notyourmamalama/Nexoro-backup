"""Alembic is configuration only: no URL in alembic.ini, one reviewed revision (DS-1), online runs
refused, offline SQL generation needs no credentials, and imports do not depend on the working
directory.

Behavioural tests run real Alembic commands. Online commands are refused inside env.py before any
settings file is read or any driver call is made; ``psycopg.connect`` and the settings loader are
patched to fail loudly if reached.
"""

import configparser
import io
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from alembic import command
from app.core.env_files import BACKEND_DIR

INI = BACKEND_DIR / "alembic.ini"


def _config(stdout: io.StringIO | None = None) -> Config:
    return Config(str(INI), stdout=stdout or io.StringIO())


def test_alembic_ini_contains_no_connection_url() -> None:
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(INI, encoding="utf-8")
    assert not parser.has_option("alembic", "sqlalchemy.url")
    text = INI.read_text(encoding="utf-8")
    assert "postgresql://" not in text and "postgres://" not in text


def test_imports_are_anchored_to_the_ini_directory() -> None:
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(INI, encoding="utf-8")
    assert parser.get("alembic", "prepend_sys_path") == "%(here)s"


def test_only_the_reviewed_ds1_revision_exists() -> None:
    """Stage 1.1 had no revisions. DS-1 adds exactly one, reviewed in ``test_principal_sql.py``;
    online migrations stay disabled, so it can only be rendered (``--sql``), never applied."""
    script = ScriptDirectory.from_config(_config())
    assert script.get_heads() == ["ds1_0001"]
    assert [r.revision for r in script.walk_revisions()] == ["ds1_0001"]
    versions = BACKEND_DIR / "alembic" / "versions"
    assert sorted(p.name for p in versions.iterdir()) == [
        ".gitkeep",
        "ds1_0001_principal_lookup.py",
    ]


@pytest.mark.parametrize(
    "run",
    [
        lambda cfg: command.upgrade(cfg, "head"),
        lambda cfg: command.current(cfg),
        lambda cfg: command.stamp(cfg, "head"),
    ],
    ids=["upgrade", "current", "stamp"],
)
def test_online_commands_are_refused_before_reading_settings_or_connecting(run: object) -> None:
    with (
        patch("psycopg.connect", side_effect=AssertionError("connection attempted")) as connect,
        patch(
            "app.db.settings.read_env_file", side_effect=AssertionError("env file read")
        ) as read_env,
        pytest.raises(RuntimeError, match="Online migrations are disabled in Stage 1.1"),
    ):
        run(_config())  # type: ignore[operator]
    connect.assert_not_called()
    read_env.assert_not_called()


def test_offline_sql_generation_needs_no_credentials_or_connection() -> None:
    out = io.StringIO()
    with (
        patch("psycopg.connect", side_effect=AssertionError("connection attempted")) as connect,
        patch("app.db.settings.read_env_file", side_effect=AssertionError("env file read")),
    ):
        command.upgrade(_config(out), "head", sql=True)
    connect.assert_not_called()
    # The point is that offline mode ran cleanly, with no connection and no credentials.
    assert "postgresql://" not in out.getvalue()


def _alembic_subprocess(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH",)}
    # Fixed argv (this interpreter + alembic + our ini); no untrusted input reaches the call.
    return subprocess.run(  # noqa: S603
        [sys.executable, "-m", "alembic", "-c", str(INI), *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_offline_mode_works_from_an_unrelated_working_directory(tmp_path: Path) -> None:
    # tmp_path has no 'app' package: imports only work because prepend_sys_path is %(here)s.
    result = _alembic_subprocess(["upgrade", "head", "--sql"], cwd=tmp_path)
    assert result.returncode == 0, result.stderr[-800:]


def test_online_mode_is_refused_from_an_unrelated_working_directory(tmp_path: Path) -> None:
    result = _alembic_subprocess(["current"], cwd=tmp_path)
    assert result.returncode != 0
    assert "Online migrations are disabled in Stage 1.1" in result.stderr
    assert "ModuleNotFoundError" not in result.stderr  # failed for the right reason


def test_version_table_lives_in_the_migration_schema() -> None:
    """I-6: migration state is in nexoro_migrations, which nexoro_app cannot use (MIG-T1)."""
    import ast

    from app.db.names import SCHEMA_MIGRATIONS

    source = (BACKEND_DIR / "alembic" / "env.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    assigned = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "VERSION_TABLE_SCHEMA" for t in node.targets)
    ]
    assert len(assigned) == 1
    assert isinstance(assigned[0], ast.Name) and assigned[0].id == "SCHEMA_MIGRATIONS"
    imports = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "app.db.names"
    ]
    assert any(alias.name == "SCHEMA_MIGRATIONS" for node in imports for alias in node.names)
    assert source.count("version_table_schema=VERSION_TABLE_SCHEMA") == 2  # offline and online
    assert SCHEMA_MIGRATIONS == "nexoro_migrations"
    assert "ONLINE_MIGRATIONS_ENABLED = False" in source  # still disabled
