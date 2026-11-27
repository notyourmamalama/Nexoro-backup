# ruff: noqa: E501, S608
"""Migration tsk1_0001 (offline): isolation, exact grants, database-enforced rules, safe rollback."""

import re
from pathlib import Path

from app.db.names import APP_ROLE
from app.memory.sql import REVISION as MEM1
from app.tasks import sql

BACKEND_DIR = Path(__file__).resolve().parent.parent
STATEMENTS = sql.upgrade_statements()
UP = "\n".join(s.sql for s in STATEMENTS)
DOWN = "\n".join(s.sql for s in sql.downgrade_statements())
TENANT_OF_CONTEXT = "tenant_id = (SELECT nexoro_sec.current_tenant_id())"
TABLES = (sql.TASKS, sql.STEPS, sql.EVENTS)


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
    assert {p[:4] for p in policies} == expected and len(policies) == 8
    for _, _, command, _, clause in policies:
        assert TENANT_OF_CONTEXT in clause
        if command == "UPDATE":
            assert f"USING ({TENANT_OF_CONTEXT}) WITH CHECK ({TENANT_OF_CONTEXT})" in clause
    assert "FOR ALL" not in UP and "FOR DELETE" not in UP


def test_history_cannot_be_rewritten_or_deleted_by_the_application_role() -> None:
    assert list(grants(sql.EVENTS)) == ["SELECT", "INSERT"]  # append-only
    assert list(grants(sql.TASKS)) == ["SELECT", "INSERT", "UPDATE"]  # tasks are never deleted
    assert list(grants(sql.STEPS)) == ["SELECT", "INSERT", "UPDATE"]
    assert "ON DELETE CASCADE" not in UP  # no cascade can erase history either


def test_a_tasks_definition_is_immutable_only_state_can_move() -> None:
    update = grants(sql.TASKS)["UPDATE"].split(", ")
    assert set(update) == {
        "status",
        "agent_id",
        "output",
        "attempts",
        "available_at",
        "claimed_by",
        "claim_expires_at",
        "error_code",
        "error_message",
        "updated_at",
        "started_at",
        "completed_at",
    }
    for fixed in (
        "tenant_id",
        "title",
        "input",
        "priority",
        "parent_task_id",
        "delegated_by_agent_id",
        "depth",
        "skill_id",
        "skill_version",
        "idempotency_key",
        "request_hash",
        "created_by",
        "created_at",
        "max_attempts",
        "origin",
    ):
        assert fixed not in update
    insert = grants(sql.TASKS)["INSERT"].split(", ")
    for never in ("attempts", "claimed_by", "created_at", "started_at", "completed_at", "output"):
        assert never not in insert  # the server's clock and the workers' claims, never the client
    assert grants(sql.EVENTS)["INSERT"] == "tenant_id, task_id, type, agent_id, actor_id, data"
    assert "seq" not in grants(sql.EVENTS)["INSERT"]  # the identity column orders the history


def test_the_lifecycle_rules_are_database_constraints_too() -> None:
    for rule in (
        "CHECK (attempts <= max_attempts)",
        "CHECK ((skill_id IS NULL) = (skill_version IS NULL))",
        "CHECK (status NOT IN ('queued', 'running', 'retrying') OR agent_id IS NOT NULL)",
        "CHECK (status <> 'running' OR (claimed_by IS NOT NULL AND claim_expires_at IS NOT NULL))",
        "CHECK ((status IN ('completed', 'failed', 'cancelled')) = (completed_at IS NOT NULL))",
        "CHECK (depth BETWEEN 0 AND 3)",
        "CHECK (max_attempts BETWEEN 1 AND 10)",
        "CHECK (priority BETWEEN 0 AND 100)",
    ):
        assert rule in UP, rule
    assert (
        "CHECK (status IN ('pending', 'queued', 'running', 'retrying', 'completed', 'failed', 'cancelled'))"
        in UP
    )
    delegation = re.search(r"CONSTRAINT tasks_delegation_rule CHECK (.*?),\n", UP)
    assert delegation is not None
    for part in (
        "(parent_task_id IS NULL) = (depth = 0)",
        "(parent_task_id IS NULL) = (delegated_by_agent_id IS NULL)",
        "(origin = 'delegation') = (parent_task_id IS NOT NULL)",
    ):
        assert part in delegation.group(1)
    assert "'task.created'" in UP and "'step.failed'" in UP and "'task.delegated'" in UP


def test_one_task_per_idempotency_key_and_the_queue_has_its_indexes() -> None:
    index = next(s.sql for s in STATEMENTS if "tasks_idempotency_key" in s.sql)
    assert "CREATE UNIQUE INDEX" in index and "(tenant_id, idempotency_key)" in index
    assert "WHERE idempotency_key IS NOT NULL" in index
    claim = next(s.sql for s in STATEMENTS if "tasks_claim_idx" in s.sql)
    assert "(tenant_id, priority DESC, created_at, id)" in claim and "'queued', 'retrying'" in claim
    assert any("tasks_lease_idx" in s.sql for s in STATEMENTS)


def test_tenant_ownership_is_a_database_constraint_on_every_relationship() -> None:
    for fk in (
        "FOREIGN KEY (agent_id, tenant_id) REFERENCES nexoro.agents (id, tenant_id)",
        "FOREIGN KEY (delegated_by_agent_id, tenant_id) REFERENCES nexoro.agents (id, tenant_id)",
        "FOREIGN KEY (skill_id, skill_version, tenant_id) REFERENCES nexoro.skill_versions (skill_id, version, tenant_id)",
        "FOREIGN KEY (conversation_id, tenant_id) REFERENCES nexoro.conversations (id, tenant_id) ON DELETE SET NULL (conversation_id)",
        "FOREIGN KEY (parent_task_id, tenant_id) REFERENCES nexoro.tasks (id, tenant_id)",
        "FOREIGN KEY (task_id, tenant_id) REFERENCES nexoro.tasks (id, tenant_id)",
    ):
        assert fk in UP, fk
    assert (
        UP.count("REFERENCES nexoro.tenants (id)") == 1
    )  # steps and events inherit it via the task
    assert "CONSTRAINT task_steps_order_key UNIQUE (task_id, step_order)" in UP


def test_the_delegation_graph_cannot_contain_a_cycle() -> None:
    update = grants(sql.TASKS)["UPDATE"].split(", ")
    assert "parent_task_id" not in update  # a parent is fixed at insert, and must already exist
    assert "depth" not in update and "ON DELETE" not in re.search(r"tasks_parent_fk.*", UP).group(0)  # type: ignore[union-attr]


def test_the_queue_needs_no_extension() -> None:
    lowered = UP.lower()
    assert "create extension" not in lowered and "pg_cron" not in lowered


def test_the_migration_asserts_its_own_boundary_per_table() -> None:
    for table in TABLES:
        assert f"tsk1 invariant: {table} privileges differ from the intended ones" in UP
    deletes = re.findall(r"'DELETE'\)\s+IS DISTINCT FROM (TRUE|FALSE)", UP)
    assert deletes == ["FALSE", "FALSE", "FALSE"]
    assert "current_tenant_id() is executable beyond its intended roles" in UP


def test_the_temporary_grants_for_creating_the_policies_are_revoked_again() -> None:
    for text in (
        "GRANT USAGE ON SCHEMA nexoro_sec TO nexoro_owner",
        "REVOKE USAGE ON SCHEMA nexoro_sec FROM nexoro_owner",
        "GRANT EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() TO nexoro_owner",
        "REVOKE EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() FROM nexoro_owner",
    ):
        assert UP.count(text) == 1, text


def test_the_revision_follows_mem1_and_rollback_refuses_data_dropping_dependents_first() -> None:
    assert sql.DOWN_REVISION == MEM1 and sql.REVISION == "tsk1_0001" and len(sql.REVISION) <= 32
    assert "CASCADE" not in DOWN
    assert (
        DOWN.index("NO FORCE ROW LEVEL SECURITY")
        < DOWN.index("RAISE EXCEPTION")
        < DOWN.index("DROP TABLE")
    )
    order = [DOWN.index(f"DROP TABLE {t}") for t in (sql.EVENTS, sql.STEPS, sql.TASKS)]
    assert order == sorted(order)
    for table in TABLES:
        assert f"EXISTS (SELECT 1 FROM {table})" in DOWN
    source = (BACKEND_DIR / "alembic" / "versions" / "tsk1_0001_tasks.py").read_text("utf-8")
    assert source.count("op.execute(") == 2 and "sa.text" not in source
