# ruff: noqa: E501, S608
"""Migration sk1_0001 (offline): isolation, exact grants, immutability, safe rollback."""

import re
from pathlib import Path

from app.agents.sql import REVISION as AG1
from app.db.names import APP_ROLE
from app.skills import sql

BACKEND_DIR = Path(__file__).resolve().parent.parent
STATEMENTS = sql.upgrade_statements()
UP = "\n".join(s.sql for s in STATEMENTS)
DOWN = "\n".join(s.sql for s in sql.downgrade_statements())
TENANT_OF_CONTEXT = "tenant_id = (SELECT nexoro_sec.current_tenant_id())"
TABLES = (sql.SKILLS, sql.VERSIONS, sql.ASSIGNMENTS)


def grants(table: str) -> list[tuple[str, str]]:
    found = re.findall(rf"GRANT (\w+)(?: \(([^)]*)\))? ON TABLE {re.escape(table)} TO (\w+)", UP)
    assert {g[2] for g in found} <= {APP_ROLE}
    return [(g[0], g[1]) for g in found]


def test_every_table_has_forced_rls_and_nothing_for_anyone_else() -> None:
    for table in TABLES:
        assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY" in UP
        assert f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY" in UP
        assert f"REVOKE ALL ON TABLE {table} FROM PUBLIC, anon, authenticated, service_role" in UP
    recipients = set(re.findall(r"GRANT [^;]*? TO (\w+)", UP))
    assert recipients == {
        APP_ROLE,
        "nexoro_owner",
    }  # the owner only for the temporary policy grants


def test_every_policy_is_for_the_application_role_and_compares_the_verified_tenant() -> None:
    policies = re.findall(
        r"CREATE POLICY (\w+) ON ([\w.]+) AS PERMISSIVE FOR (\w+) TO (\w+) (.*)", UP
    )
    expected = {
        (sql.policy_name(t, c), t, c, APP_ROLE)
        for t, (_, commands) in sql.POLICIES.items()
        for c in commands
    }
    assert {p[:4] for p in policies} == expected and len(policies) == 8
    for _, _, command, _, clause in policies:
        assert TENANT_OF_CONTEXT in clause
        if command == "UPDATE":  # a row can neither be taken from nor moved to another tenant
            assert f"USING ({TENANT_OF_CONTEXT}) WITH CHECK ({TENANT_OF_CONTEXT})" in clause
    assert "FOR ALL" not in UP


def test_grants_are_exactly_what_each_table_needs() -> None:
    assert [g[0] for g in grants(sql.SKILLS)] == ["SELECT", "INSERT", "UPDATE"]
    assert [g[0] for g in grants(sql.VERSIONS)] == [
        "SELECT",
        "INSERT",
    ]  # immutable: no UPDATE, no DELETE
    assert [g[0] for g in grants(sql.ASSIGNMENTS)] == [
        "SELECT",
        "INSERT",
        "DELETE",
    ]  # remove, never edit
    skills = dict(grants(sql.SKILLS))
    assert skills["UPDATE"] == "name, description, enabled, latest_version, updated_at"
    assert "tenant_id" not in skills["UPDATE"] and "id" not in skills["UPDATE"].split(", ")
    assert dict(grants(sql.VERSIONS))["INSERT"] == (
        "skill_id, tenant_id, version, instructions, required_tools, input_schema, output_schema"
    )
    assert dict(grants(sql.ASSIGNMENTS))["INSERT"] == "tenant_id, agent_id, skill_id, version"
    assert not any("TRUNCATE" in g or "ALL" in g for t in TABLES for _, g in grants(t))


def test_tenant_ownership_is_a_database_constraint_on_both_sides() -> None:
    assert "UNIQUE (id, tenant_id)" in UP  # skills: target of the composite keys
    assert "FOREIGN KEY (skill_id, tenant_id) REFERENCES nexoro.skills (id, tenant_id)" in UP
    assert "FOREIGN KEY (agent_id, tenant_id) REFERENCES nexoro.agents (id, tenant_id)" in UP
    assert (
        "FOREIGN KEY (skill_id, version, tenant_id) REFERENCES nexoro.skill_versions (skill_id, version, tenant_id)"
        in UP
    )
    assert "UNIQUE (skill_id, version, tenant_id)" in UP
    assert "REFERENCES nexoro.tenants (id)" in UP


def test_a_version_is_unique_and_an_agent_holds_one_version_of_a_skill() -> None:
    assert "PRIMARY KEY (skill_id, version)" in UP  # numbers never repeat
    assert "PRIMARY KEY (agent_id, skill_id)" in UP  # no duplicate assignment, whatever the version


def test_stored_contracts_are_json_objects_of_bounded_size() -> None:
    for column in ("input_schema", "output_schema"):
        assert f"pg_catalog.jsonb_typeof({column}) = 'object'" in UP
        assert f"pg_catalog.octet_length(CAST({column} AS text)) <= 20000" in UP
    assert "pg_catalog.jsonb_typeof(required_tools) = 'array'" in UP
    assert "pg_catalog.jsonb_array_length(required_tools) <= 20" in UP


def test_the_migration_asserts_its_own_boundary_per_table() -> None:
    for table in TABLES:
        assert f"sk1 invariant: {table} privileges differ from the intended ones" in UP
    assert "current_tenant_id() is executable beyond its intended roles" in UP
    delete_checks = re.findall(r"'DELETE'\)\s+IS DISTINCT FROM (TRUE|FALSE)", UP)
    assert delete_checks == ["FALSE", "FALSE", "TRUE"]  # only assignments may be deleted


def test_the_temporary_grants_for_creating_the_policies_are_revoked_again() -> None:
    for text in (
        "GRANT USAGE ON SCHEMA nexoro_sec TO nexoro_owner",
        "REVOKE USAGE ON SCHEMA nexoro_sec FROM nexoro_owner",
        "GRANT EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() TO nexoro_owner",
        "REVOKE EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() FROM nexoro_owner",
    ):
        assert UP.count(text) == 1, text


def test_the_revision_follows_ag1_and_rollback_refuses_data_dropping_dependents_first() -> None:
    assert sql.DOWN_REVISION == AG1 and sql.REVISION == "sk1_0001" and len(sql.REVISION) <= 32
    assert "CASCADE" not in UP and "CASCADE" not in DOWN
    # FORCE is lifted only so the owner can see the rows; the check comes before any DROP.
    assert (
        DOWN.index("NO FORCE ROW LEVEL SECURITY")
        < DOWN.index("RAISE EXCEPTION")
        < DOWN.index("DROP TABLE")
    )
    assert (
        DOWN.index("DROP TABLE nexoro.agent_skills")
        < DOWN.index("DROP TABLE nexoro.skill_versions")
        < DOWN.index("DROP TABLE nexoro.skills")
    )
    for table in TABLES:
        assert f"EXISTS (SELECT 1 FROM {table})" in DOWN
    source = (BACKEND_DIR / "alembic" / "versions" / "sk1_0001_skills.py").read_text("utf-8")
    assert source.count("op.execute(") == 2 and "sa.text" not in source
