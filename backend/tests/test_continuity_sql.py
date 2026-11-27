# ruff: noqa: E501, S608
"""Migration st1_0001 and the PostgreSQL handover repository (offline: SQL text and a scripted fake
database). No live evidence; nothing is applied."""

import re
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from app.agents.backfill_sql import REVISION as AV2
from app.continuity import postgres as pg
from app.continuity import sql
from app.continuity.models import HandoverState
from app.continuity.repository import NewHandover
from app.db.names import APP_ROLE
from app.db.principal_context import ContextKey
from app.db.tenant_context import TenantContextSigner
from tests.test_memory_postgres import (
    NOW,
    OTHER_TENANT,
    SECRET,
    STAMP,
    TENANT,
    USER,
    FakeDatabase,
    principal,
)

BACKEND_DIR = Path(__file__).resolve().parent.parent
UP = "\n".join(s.sql for s in sql.upgrade_statements())
DOWN = "\n".join(s.sql for s in sql.downgrade_statements())
CONTEXT = "tenant_id = (SELECT nexoro_sec.current_tenant_id())"
TASK = uuid4()
AGENT = uuid4()


def test_the_table_is_append_only_forced_rls_tenant_isolated_and_exactly_granted() -> None:
    table = sql.HANDOVERS
    assert (
        f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY" in UP
        and f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY" in UP
    )
    assert f"REVOKE ALL ON TABLE {table} FROM PUBLIC, anon, authenticated, service_role" in UP
    granted = re.findall(rf"GRANT (\w+)(?: \(([^)]*)\))? ON TABLE {re.escape(table)} TO (\w+)", UP)
    assert [(g[0], g[2]) for g in granted] == [
        ("SELECT", APP_ROLE),
        ("INSERT", APP_ROLE),
    ]  # no UPDATE, no DELETE
    assert granted[1][1].split(", ") == [
        "tenant_id",
        "task_id",
        "attempt",
        "agent_id",
        "agent_version",
        "source",
        "state",
        "created_by",
    ]
    policies = re.findall(
        rf"CREATE POLICY (\w+) ON {re.escape(table)} AS PERMISSIVE FOR (\w+) TO (\w+) (.*)", UP
    )
    assert [p[1] for p in policies] == ["SELECT", "INSERT"] and all(
        p[2] == APP_ROLE and CONTEXT in p[3] for p in policies
    )
    assert "st1 invariant" in UP and "ON DELETE CASCADE" not in UP


def test_the_rules_bounds_and_tenant_keys_are_database_constraints() -> None:
    bare = re.sub(r"CONSTRAINT \w+ ", "", UP)
    for rule in (
        "seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY",
        "CHECK (attempt >= 0)",
        "CHECK (source IN ('derived', 'recorded'))",
        "pg_catalog.jsonb_typeof(state) = 'object'",
        "pg_catalog.octet_length(CAST(state AS text)) <= 20000",
        "CHECK (agent_version IS NULL OR agent_id IS NOT NULL)",
        "FOREIGN KEY (task_id, tenant_id) REFERENCES nexoro.tasks (id, tenant_id)",
        "FOREIGN KEY (agent_id, agent_version, tenant_id) REFERENCES nexoro.agent_versions (agent_id, version, tenant_id)",
        "ON nexoro.task_handovers (tenant_id, task_id, seq DESC)",
    ):
        assert rule in bare, rule
    assert "verif" not in UP.lower()  # a handover has no verification status: it is never a fact


def test_the_temporary_grants_are_revoked_the_revision_follows_av2_and_rollback_refuses_data() -> (
    None
):
    for text in (
        "GRANT USAGE ON SCHEMA nexoro_sec TO nexoro_owner",
        "REVOKE USAGE ON SCHEMA nexoro_sec FROM nexoro_owner",
        "GRANT EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() TO nexoro_owner",
        "REVOKE EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() FROM nexoro_owner",
    ):
        assert UP.count(text) == 1, text
    assert sql.DOWN_REVISION == AV2 and sql.REVISION == "st1_0001" and len(sql.REVISION) <= 32
    assert "CASCADE" not in DOWN and DOWN.index("RAISE EXCEPTION") < DOWN.index("DROP TABLE")
    source = (BACKEND_DIR / "alembic" / "versions" / "st1_0001_task_handovers.py").read_text(
        "utf-8"
    )
    assert source.count("op.execute(") == 2 and "sa.text" not in source


@pytest.fixture
def db() -> FakeDatabase:
    return FakeDatabase()


@pytest.fixture
def repo(db: FakeDatabase) -> pg.PostgresHandoverRepository:
    signer = TenantContextSigner(ContextKey("k-1", SECRET), lambda: NOW)
    return pg.PostgresHandoverRepository(db, signer)  # type: ignore[arg-type]


def row(tenant: Any = TENANT, **changes: Any) -> tuple[Any, ...]:
    values: dict[str, Any] = {
        "seq": 1, "tenant_id": tenant, "task_id": TASK, "attempt": 1, "agent_id": AGENT, "agent_version": 1,
        "source": "derived", "state": {"objective": "o", "remaining": ["a"]}, "created_by": USER, "created_at": STAMP, **changes,
    }  # fmt: skip
    return tuple(values[c] for c in pg._COLUMNS)


NEW = NewHandover(
    task_id=TASK,
    attempt=1,
    agent_id=AGENT,
    agent_version=1,
    source="derived",
    state=HandoverState(objective="o", remaining=["a"]),
)


def test_an_insert_binds_the_callers_tenant_and_author_never_the_models(
    repo: pg.PostgresHandoverRepository, db: FakeDatabase
) -> None:
    db.script[pg._INSERT] = [row()]
    stored = repo.insert(principal(), NEW)
    assert (
        stored.tenant_id == TENANT
        and stored.state.remaining == ["a"]
        and db.begun == 1
        and db.committed == 1
    )
    text, params = db.statements()[0]
    assert (
        params[0] == TENANT
        and params[-1] == USER
        and isinstance(params[6], Jsonb)
        and text.count("%s") == 8
    )
    assert "UPDATE" not in text and "DELETE" not in text


def test_reads_name_the_tenant_newest_first_and_foreign_rows_are_never_served(
    repo: pg.PostgresHandoverRepository, db: FakeDatabase
) -> None:
    assert repo.latest(principal(), TASK) is None
    assert db.statements()[0][1] == (TENANT, TASK, 1) and "ORDER BY seq DESC LIMIT %s" in pg._LIST
    db.script[pg._LIST] = [row(seq=2), row(seq=1)]
    assert [h.seq for h in repo.list(principal(), TASK, 5)] == [2, 1]
    db.script[pg._LIST] = [row(tenant=OTHER_TENANT)]  # RLS never does this
    with pytest.raises(Exception, match="service unavailable"):
        repo.latest(principal(), TASK)
