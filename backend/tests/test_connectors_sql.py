# ruff: noqa: E501, S608
"""Migration cn1_0001 (offline): isolation, exact grants, ciphertext-only credentials, safe rollback."""

import re
from pathlib import Path

from app.connectors import sql
from app.db.names import APP_ROLE
from app.tasks.sql import REVISION as TSK1

BACKEND_DIR = Path(__file__).resolve().parent.parent
STATEMENTS = sql.upgrade_statements()
UP = "\n".join(s.sql for s in STATEMENTS)
DOWN = "\n".join(s.sql for s in sql.downgrade_statements())
TENANT_OF_CONTEXT = "tenant_id = (SELECT nexoro_sec.current_tenant_id())"
TABLES = (sql.CONNECTIONS, sql.CREDENTIALS, sql.STATES, sql.EXECUTIONS)


def grants(table: str) -> dict[str, str]:
    found = re.findall(rf"GRANT (\w+)(?: \(([^)]*)\))? ON TABLE {re.escape(table)} TO (\w+)", UP)
    assert {g[2] for g in found} == {APP_ROLE}
    return {g[0]: g[1] for g in found}


def test_every_table_has_forced_rls_and_nothing_for_anyone_else() -> None:
    for table in TABLES:
        assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY" in UP
        assert f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY" in UP
        assert f"REVOKE ALL ON TABLE {table} FROM PUBLIC, anon, authenticated, service_role" in UP
    assert set(re.findall(r"GRANT [^;]*? TO (\w+)", UP)) == {APP_ROLE, "nexoro_owner"}


def test_every_policy_is_for_the_application_role_and_compares_the_verified_tenant() -> None:
    policies = re.findall(
        r"CREATE POLICY (\w+) ON ([\w.]+) AS PERMISSIVE FOR (\w+) TO (\w+) (.*)", UP
    )
    expected = {
        (sql.policy_name(t, c), t, c, APP_ROLE)
        for t, (_, commands) in sql.POLICIES.items()
        for c in commands
    }
    assert {p[:4] for p in policies} == expected and len(policies) == 12
    for _, _, command, _, clause in policies:
        assert TENANT_OF_CONTEXT in clause
        if command == "UPDATE":
            assert f"USING ({TENANT_OF_CONTEXT}) WITH CHECK ({TENANT_OF_CONTEXT})" in clause
    assert "FOR ALL" not in UP


def test_the_database_holds_only_ciphertext_and_the_key_is_nowhere_in_it() -> None:
    credentials = next(
        s.sql for s in STATEMENTS if s.sql.startswith(f"CREATE TABLE {sql.CREDENTIALS}")
    )
    for column in ("key_id text NOT NULL", "nonce bytea NOT NULL", "ciphertext bytea NOT NULL"):
        assert column in credentials
    assert "octet_length(nonce) = 12" in credentials
    for forbidden in ("access_token", "refresh_token", "client_secret", "password", "secret text"):
        assert forbidden not in UP.lower()
    assert "pgcrypto" not in UP.lower() and "create extension" not in UP.lower()
    # credentials live apart from the connection record, so a connection read can never select them
    connections = next(
        s.sql for s in STATEMENTS if s.sql.startswith(f"CREATE TABLE {sql.CONNECTIONS}")
    )
    assert "ciphertext" not in connections and "nonce" not in connections


def test_grants_are_exact_connections_and_history_are_never_deleted() -> None:
    assert list(grants(sql.CONNECTIONS)) == ["SELECT", "INSERT", "UPDATE"]
    assert grants(sql.CONNECTIONS)["UPDATE"] == "status, revoked_at, credential_version, updated_at"
    assert list(grants(sql.EXECUTIONS)) == ["SELECT", "INSERT"]  # append-only
    assert list(grants(sql.STATES)) == ["SELECT", "INSERT", "UPDATE"]
    assert grants(sql.STATES)["UPDATE"] == "consumed_at"  # a state can only be consumed
    assert list(grants(sql.CREDENTIALS)) == ["SELECT", "INSERT", "UPDATE", "DELETE"]  # revoke wipes
    assert grants(sql.CREDENTIALS)["UPDATE"] == "key_id, nonce, ciphertext, updated_at"
    assert "connection_id" not in grants(sql.CREDENTIALS)["UPDATE"]
    for never in ("tenant_id", "connector_id", "scopes", "created_by", "label"):
        assert never not in grants(sql.CONNECTIONS)["UPDATE"]  # granted scopes never widen in place
    insert = grants(sql.CONNECTIONS)["INSERT"].split(", ")
    assert not {"status", "revoked_at", "credential_version", "created_at"} & set(insert)


def test_a_connection_is_revoked_only_with_a_timestamp_and_executions_are_consistent() -> None:
    for rule in (
        "CHECK ((status = 'revoked') = (revoked_at IS NOT NULL))",
        "CHECK (auth_type IN ('oauth2'))",
        "CHECK (pg_catalog.cardinality(scopes) BETWEEN 1 AND 20)",
        "CHECK (status IN ('active', 'revoked'))",
        "CHECK (status IN ('succeeded', 'failed', 'denied'))",
        "CHECK ((status = 'succeeded') = (error_code IS NULL))",
        "CHECK ((skill_id IS NULL) = (skill_version IS NULL))",
        "state_hash ~ '^[0-9a-f]{64}$'",
        "input_digest ~ '^[0-9a-f]{64}$'",
    ):
        assert rule in UP, rule
    assert not any(
        c in UP for c in ("output jsonb", "input jsonb", "payload")
    )  # no payload columns


def test_tenant_ownership_is_a_database_constraint_on_every_reference() -> None:
    for fk in (
        "FOREIGN KEY (connection_id, tenant_id) REFERENCES nexoro.connections (id, tenant_id)",
        "FOREIGN KEY (agent_id, tenant_id) REFERENCES nexoro.agents (id, tenant_id)",
        "FOREIGN KEY (skill_id, skill_version, tenant_id) REFERENCES nexoro.skill_versions (skill_id, version, tenant_id)",
        "FOREIGN KEY (task_id, tenant_id) REFERENCES nexoro.tasks (id, tenant_id)",
    ):
        assert fk in UP, fk
    assert UP.count("REFERENCES nexoro.tenants (id)") == 2  # connections and oauth_states
    assert "ON DELETE CASCADE" not in UP  # nothing erases history behind the application's back


def test_the_migration_asserts_its_own_boundary_per_table() -> None:
    for table in TABLES:
        assert f"cn1 invariant: {table} privileges differ from the intended ones" in UP
    deletes = re.findall(r"'DELETE'\)\s+IS DISTINCT FROM (TRUE|FALSE)", UP)
    assert deletes == ["FALSE", "TRUE", "FALSE", "FALSE"]  # only the credentials may be deleted
    assert "current_tenant_id() is executable beyond its intended roles" in UP


def test_the_temporary_grants_for_creating_the_policies_are_revoked_again() -> None:
    for text in (
        "GRANT USAGE ON SCHEMA nexoro_sec TO nexoro_owner",
        "REVOKE USAGE ON SCHEMA nexoro_sec FROM nexoro_owner",
        "GRANT EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() TO nexoro_owner",
        "REVOKE EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() FROM nexoro_owner",
    ):
        assert UP.count(text) == 1, text


def test_the_revision_follows_tsk1_and_rollback_refuses_data_dropping_dependents_first() -> None:
    assert sql.DOWN_REVISION == TSK1 and sql.REVISION == "cn1_0001" and len(sql.REVISION) <= 32
    assert "CASCADE" not in DOWN
    assert (
        DOWN.index("NO FORCE ROW LEVEL SECURITY")
        < DOWN.index("RAISE EXCEPTION")
        < DOWN.index("DROP TABLE")
    )
    order = [
        DOWN.index(f"DROP TABLE {t}")
        for t in (sql.EXECUTIONS, sql.STATES, sql.CREDENTIALS, sql.CONNECTIONS)
    ]
    assert order == sorted(order)
    for table in TABLES:
        assert f"EXISTS (SELECT 1 FROM {table})" in DOWN
    source = (BACKEND_DIR / "alembic" / "versions" / "cn1_0001_connectors.py").read_text("utf-8")
    assert source.count("op.execute(") == 2 and "sa.text" not in source
