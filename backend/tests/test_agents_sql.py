"""Agents migration ag1_0001 (offline): RLS on the verified tenant, exact grants, safe rollback."""

import re
from pathlib import Path

from app.agents import sql
from app.db.names import APP_ROLE
from app.db.tenant_sql import REVISION as TC1

BACKEND_DIR = Path(__file__).resolve().parent.parent
UP_STATEMENTS = sql.upgrade_statements()
UP = "\n".join(s.sql for s in UP_STATEMENTS)
DOWN = "\n".join(s.sql for s in sql.downgrade_statements())
TENANT_OF_CONTEXT = "tenant_id = (SELECT nexoro_sec.current_tenant_id())"


def test_the_table_is_tenant_scoped_with_forced_rls() -> None:
    assert "tenant_id uuid NOT NULL REFERENCES nexoro.tenants (id)" in UP
    assert "UNIQUE (id, tenant_id)" in UP  # target of later composite foreign keys
    assert "ENABLE ROW LEVEL SECURITY" in UP and "FORCE ROW LEVEL SECURITY" in UP
    assert "REVOKE ALL ON TABLE nexoro.agents FROM PUBLIC, anon, authenticated, service_role" in UP


def test_every_policy_is_for_the_application_role_and_compares_the_verified_tenant() -> None:
    policies = re.findall(
        r"CREATE POLICY (\w+) ON nexoro\.agents AS PERMISSIVE FOR (\w+) TO (\w+) (.*)", UP
    )
    assert {(p[0], p[1], p[2]) for p in policies} == {
        (sql.POLICY_SELECT, "SELECT", APP_ROLE),
        (sql.POLICY_INSERT, "INSERT", APP_ROLE),
        (sql.POLICY_UPDATE, "UPDATE", APP_ROLE),
    }
    for _, command, _, clause in policies:
        assert TENANT_OF_CONTEXT in clause
        if command == "UPDATE":  # a row can neither be taken from nor moved to another tenant
            assert f"USING ({TENANT_OF_CONTEXT}) WITH CHECK ({TENANT_OF_CONTEXT})" in clause
    assert "FOR ALL" not in UP and "FOR DELETE" not in UP


def test_the_application_role_gets_select_insert_and_update_only() -> None:
    grants = re.findall(r"GRANT (\w+)(?: \(([^)]*)\))? ON TABLE nexoro\.agents TO (\w+)", UP)
    assert [(g[0], g[2]) for g in grants] == [
        ("SELECT", APP_ROLE),
        ("INSERT", APP_ROLE),
        ("UPDATE", APP_ROLE),
    ]
    insert = grants[1][1].split(", ")
    update = grants[2][1].split(", ")
    assert insert == ["id", "tenant_id", "name", "description", "instructions", "enabled"]
    assert update == ["name", "description", "instructions", "enabled", "updated_at"]
    assert "tenant_id" not in update and "id" not in update  # identity can never be rewritten
    granted = [s.sql for s in UP_STATEMENTS if s.sql.startswith("GRANT")]
    assert granted and not any(p in g for g in granted for p in ("DELETE", "TRUNCATE", "ALL"))


def test_the_migration_asserts_its_own_boundary() -> None:
    check = sql._TABLE_BOUNDARY_CHECK
    for privilege in ("DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"):
        assert f"'{APP_ROLE}', 'nexoro.agents', '{privilege}'" in check
    assert "agents privileges are wider than intended" in check
    assert "current_tenant_id() is executable beyond its intended roles" in UP


def test_the_temporary_grants_for_creating_the_policies_are_revoked_again() -> None:
    assert UP.count("GRANT USAGE ON SCHEMA nexoro_sec TO nexoro_owner") == 1
    assert UP.count("REVOKE USAGE ON SCHEMA nexoro_sec FROM nexoro_owner") == 1
    assert UP.count("GRANT EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() TO nexoro_owner") == 1
    assert (
        UP.count("REVOKE EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() FROM nexoro_owner") == 1
    )


def test_the_revision_follows_the_tenant_context_and_rollback_refuses_data() -> None:
    assert sql.DOWN_REVISION == TC1 and len(sql.REVISION) <= 32
    assert DOWN.index("IF EXISTS") < DOWN.index("DROP TABLE") and "CASCADE" not in DOWN
    source = (BACKEND_DIR / "alembic" / "versions" / "ag1_0001_agents.py").read_text("utf-8")
    assert source.count("op.execute(") == 2 and "sa.text" not in source
