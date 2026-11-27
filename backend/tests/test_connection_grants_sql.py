# ruff: noqa: E501, S608
"""Migration cn2_0001 and the PostgreSQL grant methods (offline: SQL text and a scripted fake
database; no live evidence, nothing is applied)."""

import re
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from app.connectors import grants_sql as sql
from app.connectors import postgres as pg
from app.connectors.sql import REVISION as CN1
from app.core.security.contracts import TenantNotFoundError
from app.db.names import APP_ROLE
from app.db.principal_context import ContextKey
from app.db.tenant_context import TenantContextSigner
from app.skills.errors import ConflictError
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


def test_forced_rls_exact_grants_and_tenant_policies() -> None:
    table = sql.GRANTS
    assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY" in UP
    assert f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY" in UP
    assert f"REVOKE ALL ON TABLE {table} FROM PUBLIC, anon, authenticated, service_role" in UP
    found = re.findall(rf"GRANT (\w+)(?: \(([^)]*)\))? ON TABLE {re.escape(table)} TO (\w+)", UP)
    assert {g[2] for g in found} == {APP_ROLE}
    assert [g[0] for g in found] == ["SELECT", "INSERT", "DELETE"]  # never UPDATE: made or removed
    assert (
        dict((g[0], g[1]) for g in found)["INSERT"]
        == "connection_id, agent_id, tenant_id, granted_by"
    )
    policies = re.findall(
        r"CREATE POLICY (\w+) ON ([\w.]+) AS PERMISSIVE FOR (\w+) TO (\w+) (.*)", UP
    )
    assert [p[2] for p in policies] == ["SELECT", "INSERT", "DELETE"] and len(policies) == 3
    assert all(p[3] == APP_ROLE and CONTEXT in p[4] for p in policies)
    assert "FOR ALL" not in UP and "FOR UPDATE" not in UP
    assert "cn2 invariant" in UP and re.search(r"'DELETE'\)\s+IS DISTINCT FROM TRUE", UP)


def test_a_grant_can_only_join_an_agent_and_a_connection_of_one_tenant() -> None:
    assert "PRIMARY KEY (connection_id, agent_id)" in UP  # one grant per pair
    assert (
        "FOREIGN KEY (connection_id, tenant_id) REFERENCES nexoro.connections (id, tenant_id)" in UP
    )
    assert "FOREIGN KEY (agent_id, tenant_id) REFERENCES nexoro.agents (id, tenant_id)" in UP
    assert "ON DELETE CASCADE" not in UP  # a connection is never deleted, so nothing cascades
    assert "REFERENCES nexoro.tenants" not in UP  # the tenant comes through the composite keys


def test_the_temporary_grants_are_revoked_the_revision_follows_cn1_and_rollback_refuses_data() -> (
    None
):
    for text in (
        "GRANT USAGE ON SCHEMA nexoro_sec TO nexoro_owner",
        "REVOKE USAGE ON SCHEMA nexoro_sec FROM nexoro_owner",
        "GRANT EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() TO nexoro_owner",
        "REVOKE EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() FROM nexoro_owner",
    ):
        assert UP.count(text) == 1, text
    assert sql.DOWN_REVISION == CN1 and sql.REVISION == "cn2_0001" and len(sql.REVISION) <= 32
    assert "CASCADE" not in DOWN
    assert (
        DOWN.index("NO FORCE ROW LEVEL SECURITY")
        < DOWN.index("RAISE EXCEPTION")
        < DOWN.index("DROP TABLE")
    )
    assert f"EXISTS (SELECT 1 FROM {sql.GRANTS})" in DOWN
    source = (BACKEND_DIR / "alembic" / "versions" / "cn2_0001_connection_grants.py").read_text(
        "utf-8"
    )
    assert source.count("op.execute(") == 2 and "sa.text" not in source


@pytest.fixture
def db() -> FakeDatabase:
    return FakeDatabase()


@pytest.fixture
def repo(db: FakeDatabase) -> pg.PostgresConnectorRepository:
    signer = TenantContextSigner(ContextKey("k-1", SECRET), lambda: NOW)
    return pg.PostgresConnectorRepository(db, signer)  # type: ignore[arg-type]


def test_a_grant_is_inserted_with_the_callers_tenant_and_identity_and_read_back(
    repo: pg.PostgresConnectorRepository, db: FakeDatabase
) -> None:
    connection, agent = uuid4(), uuid4()
    db.script[pg._INSERT_GRANT] = [(connection, agent, TENANT, USER, STAMP)]
    grant = repo.add_grant(principal(), connection, agent)
    assert (grant.tenant_id, grant.granted_by) == (TENANT, USER)
    insert = next(c for c in db.statements() if c[0] == pg._INSERT_GRANT)
    assert insert[1] == (connection, agent, TENANT, USER)
    assert any(c[0] == pg._INSERT_EVENT for c in db.statements())  # audited in the same transaction
    db.script[pg._INSERT_GRANT] = [(connection, agent, OTHER_TENANT, USER, STAMP)]
    with pytest.raises(Exception, match="service unavailable"):  # a foreign row is never served
        repo.add_grant(principal(), connection, agent)


def test_removal_is_a_tenant_scoped_delete_and_reports_whether_anything_was_removed(
    repo: pg.PostgresConnectorRepository, db: FakeDatabase
) -> None:
    connection, agent = uuid4(), uuid4()
    assert repo.remove_grant(principal(), connection, agent) is False
    db.script[pg._DELETE_GRANT] = [(agent,)]
    assert repo.remove_grant(principal(), connection, agent) is True
    sql_text, params = next(c for c in db.statements() if c[0] == pg._DELETE_GRANT)
    assert params == (TENANT, connection, agent) and sql_text.startswith("DELETE FROM nexoro.")
    assert any(c[0] == pg._INSERT_EVENT for c in db.statements())


def test_listing_filters_are_bound_and_duplicates_and_foreign_ids_map_to_domain_errors(
    repo: pg.PostgresConnectorRepository, db: FakeDatabase
) -> None:
    connection, agent = uuid4(), uuid4()
    repo.list_grants(principal(), connection_id=connection, agent_id=agent)
    text, params = db.statements()[-1]
    assert params == (TENANT, connection, agent)
    assert (
        "connection_id = %s AND agent_id = %s" in text and "ORDER BY created_at, agent_id" in text
    )
    db.script[pg._INSERT_GRANT] = error(IntegrityError, "23505")
    with pytest.raises(ConflictError):
        repo.add_grant(principal(), connection, agent)
    db.script[pg._INSERT_GRANT] = error(IntegrityError, "23503")
    with pytest.raises(TenantNotFoundError):  # the composite key refused a cross-tenant pair
        repo.add_grant(principal(), connection, agent)
