# ruff: noqa: E501, S608
"""Migration mem1_0001 (offline): isolation, exact grants, database-enforced rules, safe rollback."""

import re
from pathlib import Path

from app.db.names import APP_ROLE
from app.memory import sql
from app.skills.sql import REVISION as SK1

BACKEND_DIR = Path(__file__).resolve().parent.parent
STATEMENTS = sql.upgrade_statements()
UP = "\n".join(s.sql for s in STATEMENTS)
DOWN = "\n".join(s.sql for s in sql.downgrade_statements())
TENANT_OF_CONTEXT = "tenant_id = (SELECT nexoro_sec.current_tenant_id())"
TABLES = (sql.MEMORIES, sql.CONVERSATIONS, sql.MESSAGES, sql.SUMMARIES)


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
    assert {p[:4] for p in policies} == expected and len(policies) == 13
    for _, _, command, _, clause in policies:
        assert TENANT_OF_CONTEXT in clause
        if command == "UPDATE":
            assert f"USING ({TENANT_OF_CONTEXT}) WITH CHECK ({TENANT_OF_CONTEXT})" in clause
    assert "FOR ALL" not in UP


def test_messages_are_immutable_and_only_conversations_and_memories_can_be_deleted() -> None:
    assert list(grants(sql.MESSAGES)) == ["SELECT", "INSERT"]  # no UPDATE: the original stays
    assert list(grants(sql.SUMMARIES)) == ["SELECT", "INSERT", "UPDATE"]
    assert list(grants(sql.MEMORIES)) == ["SELECT", "INSERT", "UPDATE", "DELETE"]
    assert list(grants(sql.CONVERSATIONS)) == ["SELECT", "INSERT", "UPDATE", "DELETE"]
    # messages and summaries leave only through the conversation (ON DELETE CASCADE)
    assert UP.count("ON DELETE CASCADE") == 2


def test_a_memory_can_only_be_archived_never_edited_in_place() -> None:
    assert grants(sql.MEMORIES)["UPDATE"] == "status, archived_at, archived_reason, updated_at"
    assert "content" not in grants(sql.MEMORIES)["UPDATE"]
    insert = grants(sql.MEMORIES)["INSERT"].split(", ")
    assert "content_tsv" not in insert and "created_at" not in insert and "status" not in insert
    assert "tenant_id" not in grants(sql.CONVERSATIONS)["UPDATE"]
    assert grants(sql.CONVERSATIONS)["UPDATE"] == "message_count, last_message_at, updated_at"


def test_the_rules_the_application_relies_on_are_database_constraints_too() -> None:
    assert "CHECK ((category = 'business') = (subject_ref IS NULL))" in UP
    assert "CHECK (source_kind <> 'agent_inferred' OR verification = 'unverified')" in UP
    assert "CHECK ((status = 'archived') = (archived_at IS NOT NULL))" in UP
    assert "CHECK (agent_id IS NULL OR role = 'agent')" in UP
    assert "CONSTRAINT messages_order_key UNIQUE (conversation_id, seq)" in UP


def test_one_active_verified_fact_per_key_is_a_unique_index() -> None:
    index = next(s.sql for s in STATEMENTS if "memories_one_verified_key" in s.sql)
    assert "CREATE UNIQUE INDEX" in index
    assert "(tenant_id, category, COALESCE(subject_ref, ''), fact_key)" in index
    assert "WHERE status = 'active' AND verification = 'verified' AND fact_key IS NOT NULL" in index


def test_tenant_ownership_is_a_database_constraint_on_every_relationship() -> None:
    assert (
        "FOREIGN KEY (supersedes, tenant_id) REFERENCES nexoro.memories (id, tenant_id) ON DELETE SET NULL (supersedes)"
        in UP
    )
    assert (
        "FOREIGN KEY (conflicts_with, tenant_id) REFERENCES nexoro.memories (id, tenant_id) ON DELETE SET NULL (conflicts_with)"
        in UP
    )
    assert UP.count("REFERENCES nexoro.agents (id, tenant_id)") == 2  # conversations and messages
    assert (
        "FOREIGN KEY (conversation_id, tenant_id) REFERENCES nexoro.conversations (id, tenant_id) ON DELETE CASCADE"
        in UP
    )
    assert (
        UP.count("REFERENCES nexoro.tenants (id)") == 2
    )  # memories and conversations hold the tenant
    assert "tenant_id uuid NOT NULL" in UP


def test_search_is_postgresql_full_text_with_no_extension() -> None:
    assert (
        UP.count("tsvector GENERATED ALWAYS AS (pg_catalog.to_tsvector('simple', content)) STORED")
        == 2
    )
    assert "USING gin (content_tsv)" in UP
    lowered = UP.lower()
    assert "vector(" not in lowered.replace("tsvector", "") and "create extension" not in lowered


def test_the_migration_asserts_its_own_boundary_per_table() -> None:
    for table in TABLES:
        assert f"mem1 invariant: {table} privileges differ from the intended ones" in UP
    deletes = re.findall(r"'DELETE'\)\s+IS DISTINCT FROM (TRUE|FALSE)", UP)
    assert deletes == [
        "TRUE",
        "TRUE",
        "FALSE",
        "FALSE",
    ]  # memories, conversations, messages, summaries
    assert "current_tenant_id() is executable beyond its intended roles" in UP


def test_the_temporary_grants_for_creating_the_policies_are_revoked_again() -> None:
    for text in (
        "GRANT USAGE ON SCHEMA nexoro_sec TO nexoro_owner",
        "REVOKE USAGE ON SCHEMA nexoro_sec FROM nexoro_owner",
        "GRANT EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() TO nexoro_owner",
        "REVOKE EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() FROM nexoro_owner",
    ):
        assert UP.count(text) == 1, text


def test_the_revision_follows_sk1_and_rollback_refuses_data_dropping_dependents_first() -> None:
    assert sql.DOWN_REVISION == SK1 and sql.REVISION == "mem1_0001" and len(sql.REVISION) <= 32
    assert "CASCADE" not in DOWN.replace("ON DELETE CASCADE", "") and "CASCADE" not in DOWN
    assert (
        DOWN.index("NO FORCE ROW LEVEL SECURITY")
        < DOWN.index("RAISE EXCEPTION")
        < DOWN.index("DROP TABLE")
    )
    order = [
        DOWN.index(f"DROP TABLE {t}")
        for t in (sql.SUMMARIES, sql.MESSAGES, sql.CONVERSATIONS, sql.MEMORIES)
    ]
    assert order == sorted(order)
    for table in TABLES:
        assert f"EXISTS (SELECT 1 FROM {table})" in DOWN
    source = (BACKEND_DIR / "alembic" / "versions" / "mem1_0001_memory.py").read_text("utf-8")
    assert source.count("op.execute(") == 2 and "sa.text" not in source
