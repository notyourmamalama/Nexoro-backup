"""Alembic is configuration only: no URL in alembic.ini, one reviewed revision (DS-1), online runs
refused, offline SQL generation needs no credentials, and imports do not depend on the working
directory.

Behavioural tests run real Alembic commands. Online commands are refused inside env.py before any
settings file is read or any driver call is made; ``psycopg.connect`` and the settings loader are
patched to fail loudly if reached.
"""

import configparser
import io
import logging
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
from tests.conftest import logging_restored

pytestmark = [pytest.mark.registry, pytest.mark.usefixtures("restore_logging")]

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


def test_only_the_reviewed_revisions_exist() -> None:
    """Stage 1.1 had no revisions. DS-1 adds exactly one, reviewed in ``test_principal_sql.py``;
    online migrations stay disabled, so it can only be rendered (``--sql``), never applied."""
    script = ScriptDirectory.from_config(_config())
    assert script.get_heads() == ["ch1_0001"]
    assert [r.revision for r in script.walk_revisions()] == [
        "ch1_0001",
        "nt1_0001",
        "ac1_0001",
        "tm1_0001",
        "wn1_0001",
        "pl2_0001",
        "ev2_0001",
        "tk1_0001",
        "pl1_0001",
        "dk1_0001",
        "dp1_0001",
        "rw1_0001",
        "ad12_0001",
        "ad11_0001",
        "ad10_0001",
        "ad9_0001",
        "ad8_0001",
        "ad7_0001",
        "ad6_0001",
        "ad5_0001",
        "ad4_0001",
        "ad3_0001",
        "ad2_0001",
        "ad1_0001",
        "rl1_0001",
        "rr1_0001",
        "ph1_0001",
        "ck1_0001",
        "dl2_0001",
        "dl1_0001",
        "fl1_0001",
        "bg2_0001",
        "cm1_0001",
        "rp1_0001",
        "ib1_0001",
        "ai1_0001",
        "co1_0001",
        "bg1_0001",
        "cv1_0001",
        "tr1_0001",
        "sb1_0001",
        "us1_0001",
        "st1_0001",
        "av2_0001",
        "av1_0001",
        "kn1_0001",
        "ev1_0001",
        "ap1_0001",
        "tsk2_0001",
        "cn2_0001",
        "cn1_0001",
        "tsk1_0001",
        "mem1_0001",
        "sk1_0001",
        "ag1_0001",
        "tc1_0001",
        "ds1_0001",
    ]
    versions = BACKEND_DIR / "alembic" / "versions"
    assert sorted(p.name for p in versions.iterdir()) == [
        ".gitkeep",
        "ac1_0001_person_names.py",
        "ad10_0001_permissions.py",
        "ad11_0001_entitlements.py",
        "ad12_0001_monitoring.py",
        "ad1_0001_admin_tenant.py",
        "ad2_0001_admin_status.py",
        "ad3_0001_agent_stop.py",
        "ad4_0001_global_stop.py",
        "ad5_0001_lead_agent.py",
        "ad6_0001_specialist.py",
        "ad7_0001_configure.py",
        "ad8_0001_skills.py",
        "ad9_0001_integrations.py",
        "ag1_0001_agents.py",
        "ai1_0001_agent_identity_channels.py",
        "ap1_0001_approvals.py",
        "av1_0001_agent_versions.py",
        "av2_0001_agent_version_backfill.py",
        "bg1_0001_token_budgets.py",
        "bg2_0001_platform_counters.py",
        "ch1_0001_chat_names.py",
        "ck1_0001_channel_kinds.py",
        "cm1_0001_connection_lifecycle.py",
        "cn1_0001_connectors.py",
        "cn2_0001_connection_grants.py",
        "co1_0001_agent_coordinator.py",
        "cv1_0001_conversation_events.py",
        "dk1_0001_agent_desktops.py",
        "dl1_0001_channel_drafts.py",
        "dl2_0001_draft_reconciled_by.py",
        "dp1_0001_dispatch_targets.py",
        "ds1_0001_principal_lookup.py",
        "ev1_0001_evaluations.py",
        "ev2_0001_task_pictures.py",
        "fl1_0001_files.py",
        "ib1_0001_inbound_event_processing.py",
        "kn1_0001_knowledge.py",
        "mem1_0001_memory.py",
        "nt1_0001_notice_marks.py",
        "ph1_0001_phone_inbound.py",
        "pl1_0001_plans_subscriptions.py",
        "pl2_0001_contract_state.py",
        "rl1_0001_channel_relink.py",
        "rp1_0001_reply_proposals.py",
        "rr1_0001_refresh_refusals.py",
        "rw1_0001_role_writes.py",
        "sb1_0001_sandbox_executions.py",
        "sk1_0001_skills.py",
        "st1_0001_task_handovers.py",
        "tc1_0001_tenant_context.py",
        "tk1_0001_pause_control.py",
        "tm1_0001_team_members.py",
        "tr1_0001_agent_version_tier.py",
        "tsk1_0001_tasks.py",
        "tsk2_0001_task_tool_scope.py",
        "us1_0001_usage_accounting.py",
        "wn1_0001_workspace_names.py",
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


def test_logging_is_restored_after_an_in_process_alembic_command(
    request: pytest.FixtureRequest,
) -> None:
    assert "restore_logging" in request.fixturenames  # every test in this module is covered
    canary = logging.getLogger("nexoro.test.logging-canary")
    root = logging.getLogger()

    def state() -> tuple[object, ...]:  # pytest's capture handlers are pytest's business
        ours = [h for h in root.handlers if not type(h).__module__.startswith("_pytest")]
        return canary.disabled, root.level, ours

    before = state()
    with logging_restored():
        command.upgrade(_config(io.StringIO()), "head", sql=True)
        assert canary.disabled  # the damage is real, so this check cannot pass by doing nothing
    assert state() == before
