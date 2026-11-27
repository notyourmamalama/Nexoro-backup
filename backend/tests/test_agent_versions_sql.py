# ruff: noqa: E501, S608
"""Migration av1_0001 and the PostgreSQL agent-version repository (offline: SQL text and a scripted
fake database). No live evidence; nothing is applied."""

import re
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from app.agents import postgres as pg
from app.agents import version_sql as sql
from app.db.names import APP_ROLE
from app.db.principal_context import ContextKey
from app.db.tenant_context import TenantContextSigner
from app.knowledge.sql import REVISION as KN1
from app.skills.errors import ConflictError
from app.tasks import approval_sql, scope_sql
from app.tasks.sql import TASKS
from tests.test_memory_postgres import (
    NOW,
    OTHER_TENANT,
    SECRET,
    STAMP,
    TENANT,
    USER,
    FakeDatabase,
    error,
    principal,
)

BACKEND_DIR = Path(__file__).resolve().parent.parent
UP = "\n".join(s.sql for s in sql.upgrade_statements())
DOWN = "\n".join(s.sql for s in sql.downgrade_statements())
CONTEXT = "tenant_id = (SELECT nexoro_sec.current_tenant_id())"
TABLES = (sql.VERSIONS, sql.PUBLICATIONS)
AGENT = uuid4()


def test_both_tables_are_insert_only_forced_rls_tenant_isolated_and_exactly_granted() -> None:
    for table in TABLES:
        assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY" in UP, table
        assert f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY" in UP, table
        assert f"REVOKE ALL ON TABLE {table} FROM PUBLIC, anon, authenticated, service_role" in UP
        granted = re.findall(
            rf"GRANT (\w+)(?: \(([^)]*)\))? ON TABLE {re.escape(table)} TO (\w+)", UP
        )
        assert [(g[0], g[2]) for g in granted] == [
            ("SELECT", APP_ROLE),
            ("INSERT", APP_ROLE),
        ]  # no UPDATE, no DELETE
        policies = re.findall(
            rf"CREATE POLICY (\w+) ON {re.escape(table)} AS PERMISSIVE FOR (\w+) TO (\w+) (.*)", UP
        )
        assert [p[1] for p in policies] == ["SELECT", "INSERT"]
        assert all(p[2] == APP_ROLE and CONTEXT in p[3] for p in policies), table
    assert UP.count("av1 invariant") >= 3  # both tables and tasks are asserted inside the migration
    assert "ON DELETE CASCADE" not in UP and "REFERENCES nexoro.tenants" not in UP


def test_a_version_is_immutable_its_columns_bounded_and_keyed_by_tenant() -> None:
    insert = re.search(rf"GRANT INSERT \(([^)]*)\) ON TABLE {re.escape(sql.VERSIONS)}", UP)
    assert insert is not None and insert.group(1).split(", ") == [
        "agent_id",
        "tenant_id",
        "version",
        "instructions",
        "created_by",
    ]
    bare = re.sub(r"CONSTRAINT \w+ ", "", UP)
    for rule in (
        "CHECK (version >= 1)",
        "CHECK (pg_catalog.char_length(instructions) BETWEEN 1 AND 8000)",
        "PRIMARY KEY (agent_id, version)",
        "FOREIGN KEY (agent_id, tenant_id) REFERENCES nexoro.agents (id, tenant_id)",
        "UNIQUE (agent_id, version, tenant_id)",
        "seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY",
        "FOREIGN KEY (agent_id, version, tenant_id) REFERENCES nexoro.agent_versions (agent_id, version, tenant_id)",
        "ON nexoro.agent_publications (tenant_id, agent_id, seq DESC)",
    ):
        assert rule in bare, rule
    assert (
        "GRANT UPDATE" not in UP.split("tasks: the pinned agent version")[0]
    )  # nothing before the tasks step updates


def test_the_task_pin_is_a_composite_foreign_key_granted_exactly_and_reasserted() -> None:
    pin = next(s.sql for s in sql.upgrade_statements() if "ADD COLUMN agent_version" in s.sql)
    assert pin.startswith(f"ALTER TABLE {TASKS}")
    assert "CHECK (agent_version >= 1)" in pin
    assert "CHECK (agent_version IS NULL OR agent_id IS NOT NULL)" in pin  # a pin needs an agent
    assert (
        "FOREIGN KEY (agent_id, agent_version, tenant_id) REFERENCES nexoro.agent_versions (agent_id, version, tenant_id)"
        in pin
    )
    assert (
        f"GRANT INSERT (agent_version), UPDATE (agent_version) ON TABLE {TASKS} TO {APP_ROLE}" in UP
    )
    assert sql._TASK_INSERT == (*scope_sql._INSERT, "agent_version")
    assert sql._TASK_UPDATE == (*approval_sql._TASK_UPDATE_WITH_ATTEMPTS, "agent_version")
    assert "agent_version integer NOT NULL" not in pin  # tasks that existed have no pin: nullable
    check = [
        s.sql
        for s in sql.upgrade_statements()
        if "tasks: privileges" in s.label or f"'{TASKS}'" in s.sql and "av1 invariant" in s.sql
    ]
    assert (
        check and "'agent_version'" in check[0]
    )  # the boundary check names the new column on both lists


def test_the_temporary_grants_are_revoked_the_revision_follows_kn1_and_rollback_refuses_data() -> (
    None
):
    for text in (
        "GRANT USAGE ON SCHEMA nexoro_sec TO nexoro_owner",
        "REVOKE USAGE ON SCHEMA nexoro_sec FROM nexoro_owner",
        "GRANT EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() TO nexoro_owner",
        "REVOKE EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() FROM nexoro_owner",
    ):
        assert UP.count(text) == 1, text
    assert sql.DOWN_REVISION == KN1 and sql.REVISION == "av1_0001" and len(sql.REVISION) <= 32
    assert "CASCADE" not in DOWN and DOWN.index("RAISE EXCEPTION") < DOWN.index(
        "DROP COLUMN agent_version"
    )
    assert DOWN.index("DROP TABLE nexoro.agent_publications") < DOWN.index(
        "DROP TABLE nexoro.agent_versions"
    )
    source = (BACKEND_DIR / "alembic" / "versions" / "av1_0001_agent_versions.py").read_text(
        "utf-8"
    )
    assert source.count("op.execute(") == 2 and "sa.text" not in source


# ---------------------------------------------------------------------------- repository


@pytest.fixture
def db() -> FakeDatabase:
    return FakeDatabase()


@pytest.fixture
def repo(db: FakeDatabase) -> pg.PostgresAgentRepository:
    signer = TenantContextSigner(ContextKey("k-1", SECRET), lambda: NOW)
    return pg.PostgresAgentRepository(db, signer)  # type: ignore[arg-type]


def vrow(tenant: Any = TENANT, **changes: Any) -> tuple[Any, ...]:
    values: dict[str, Any] = {
        "agent_id": AGENT, "tenant_id": tenant, "version": 1, "instructions": "work",
        "created_by": USER, "created_at": STAMP, "tier": "worker", **changes,
    }  # fmt: skip
    return tuple(values[c] for c in pg._VERSION_COLUMNS.split(", "))


def names(db: FakeDatabase) -> list[str]:
    return [s for s, _ in db.statements()]


def test_creating_a_version_locks_the_agent_then_numbers_and_inserts_in_one_transaction(
    repo: pg.PostgresAgentRepository, db: FakeDatabase
) -> None:
    db.script[pg._LOCK_AGENT] = [(AGENT,)]
    db.script[pg._INSERT_VERSION] = [vrow(version=4)]
    made = repo.create_version(principal(), AGENT, "x'; DROP TABLE nexoro.agents; --")
    assert made is not None and made.version == 4 and made.tenant_id == TENANT
    assert names(db) == [pg._LOCK_AGENT, pg._INSERT_VERSION] and db.begun == 1 and db.committed == 1
    assert db.statements()[0][1] == (TENANT, AGENT)
    params = db.statements()[1][1]
    assert params == (
        AGENT,
        TENANT,
        TENANT,
        AGENT,
        "x'; DROP TABLE nexoro.agents; --",
        USER,
        "worker",
    )  # bound, tenant and author from the principal
    assert (
        "UPDATE" not in pg._INSERT_VERSION
        and "MAX(version)" in pg._INSERT_VERSION
        and "DROP" not in pg._INSERT_VERSION
    )


def test_creating_a_version_of_an_unknown_agent_inserts_nothing_and_a_clash_is_a_conflict(
    repo: pg.PostgresAgentRepository, db: FakeDatabase
) -> None:
    assert repo.create_version(principal(), AGENT, "x") is None
    assert names(db) == [pg._LOCK_AGENT]  # no insert without the agent
    db.script[pg._LOCK_AGENT] = [(AGENT,)]
    db.script[pg._INSERT_VERSION] = error(IntegrityError, "23505")
    with pytest.raises(ConflictError):
        repo.create_version(principal(), AGENT, "x")


def test_publishing_locks_checks_the_version_and_appends_one_record_only_when_it_changes(
    repo: pg.PostgresAgentRepository, db: FakeDatabase
) -> None:
    db.script[pg._LOCK_AGENT] = [(AGENT,)]
    db.script[pg._GET_VERSION] = [vrow(version=2)]
    db.script[pg._LATEST_PUBLISHED] = [(1,)]
    found = repo.publish_version(principal(), AGENT, 2)
    assert found is not None and found.version == 2
    assert names(db) == [
        pg._LOCK_AGENT,
        pg._GET_VERSION,
        pg._LATEST_PUBLISHED,
        pg._INSERT_PUBLICATION,
    ]
    assert db.statements()[-1][1] == (TENANT, AGENT, 2, USER) and db.begun == 1
    db.calls.clear()
    db.script[pg._LATEST_PUBLISHED] = [(2,)]  # already current
    assert repo.publish_version(principal(), AGENT, 2) is not None
    assert pg._INSERT_PUBLICATION not in names(db)
    db.calls.clear()
    db.script[pg._GET_VERSION] = []  # no such version
    assert repo.publish_version(principal(), AGENT, 9) is None
    assert pg._INSERT_PUBLICATION not in names(db) and pg._LATEST_PUBLISHED not in names(db)
    db.calls.clear()
    db.script[pg._LOCK_AGENT] = []  # no such agent
    assert repo.publish_version(principal(), AGENT, 2) is None and names(db) == [pg._LOCK_AGENT]


def test_the_first_publication_has_nothing_to_compare_with(
    repo: pg.PostgresAgentRepository, db: FakeDatabase
) -> None:
    db.script[pg._LOCK_AGENT] = [(AGENT,)]
    db.script[pg._GET_VERSION] = [vrow()]
    assert repo.publish_version(principal(), AGENT, 1) is not None
    assert names(db)[-1] == pg._INSERT_PUBLICATION


def test_reads_name_the_tenant_and_the_current_version_is_the_newest_publication(
    repo: pg.PostgresAgentRepository, db: FakeDatabase
) -> None:
    assert (
        repo.get_version(principal(), AGENT, 1) is None
        and repo.current_version(principal(), AGENT) is None
    )
    assert repo.list_versions(principal(), AGENT) == []
    for _, params in db.statements():
        assert params[0] == TENANT
    assert db.statements()[0][1] == (TENANT, AGENT, 1)
    assert db.statements()[1][1] == (TENANT, AGENT, TENANT, AGENT)
    assert (
        "ORDER BY p.seq DESC LIMIT 1" in pg._CURRENT_VERSION
        and "ORDER BY seq DESC LIMIT 1" in pg._LATEST_PUBLISHED
    )
    assert "ORDER BY version" in pg._LIST_VERSIONS
    db.script[pg._CURRENT_VERSION] = [vrow(version=3)]
    current = repo.current_version(principal(), AGENT)
    assert current is not None and current.version == 3


def test_a_row_of_another_tenant_or_a_duplicate_answer_is_never_served(
    repo: pg.PostgresAgentRepository, db: FakeDatabase
) -> None:
    db.script[pg._GET_VERSION] = [vrow(tenant=OTHER_TENANT)]  # RLS never does this
    with pytest.raises(Exception, match="service unavailable"):
        repo.get_version(principal(), AGENT, 1)
    db.script[pg._CURRENT_VERSION] = [vrow(), vrow()]
    with pytest.raises(Exception, match="service unavailable"):
        repo.current_version(principal(), AGENT)
