# ruff: noqa: E501, S608
"""Migration ev1_0001 and the PostgreSQL evaluation repository (offline: SQL text and a scripted fake
database). No live evidence; nothing is applied."""

import re
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb
from sqlalchemy.exc import IntegrityError

from app.db.names import APP_ROLE
from app.db.principal_context import ContextKey
from app.db.tenant_context import TenantContextSigner
from app.evaluation import postgres as pg
from app.evaluation import sql
from app.evaluation.models import CriterionResult, Evaluation, Verdict
from app.skills.errors import ConflictError
from app.tasks.approval_sql import REVISION as AP1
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
TASK = uuid4()


def test_the_table_is_append_only_tenant_isolated_and_exactly_granted() -> None:
    table = sql.EVALUATIONS
    assert (
        f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY" in UP
        and f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY" in UP
    )
    assert f"REVOKE ALL ON TABLE {table} FROM PUBLIC, anon, authenticated, service_role" in UP
    found = re.findall(rf"GRANT (\w+)(?: \(([^)]*)\))? ON TABLE {re.escape(table)} TO (\w+)", UP)
    assert [(g[0], g[2]) for g in found] == [
        ("SELECT", APP_ROLE),
        ("INSERT", APP_ROLE),
    ]  # no UPDATE, no DELETE
    insert = dict((g[0], g[1]) for g in found)["INSERT"].split(", ")
    assert "created_at" not in insert and "id" in insert and "criteria" in insert
    policies = re.findall(
        r"CREATE POLICY (\w+) ON ([\w.]+) AS PERMISSIVE FOR (\w+) TO (\w+) (.*)", UP
    )
    assert [p[2] for p in policies] == ["SELECT", "INSERT"] and all(
        p[3] == APP_ROLE and CONTEXT in p[4] for p in policies
    )
    assert "ev1 invariant" in UP and re.search(r"'DELETE'\)\s+IS DISTINCT FROM FALSE", UP)


def test_the_rules_bounds_and_tenant_keys_are_database_constraints() -> None:
    for rule in (
        "CHECK (profile IN ('default', 'strict', 'custom'))",
        "CHECK (verdict IN ('pass', 'fail'))",
        "CHECK (score BETWEEN 0 AND 100)",
        "CHECK (threshold BETWEEN 0 AND 100)",
        "config_digest ~ '^[0-9a-f]{64}$'",
        "UNIQUE (tenant_id, task_id, profile, config_digest)",
        "FOREIGN KEY (task_id, tenant_id) REFERENCES nexoro.tasks (id, tenant_id)",
        "FOREIGN KEY (agent_id, tenant_id) REFERENCES nexoro.agents (id, tenant_id)",
    ):
        assert rule in UP, rule
    assert "<= 20000" in UP and "<= 4000" in UP  # bounded JSON: codes and counters, never payloads
    assert "ON DELETE CASCADE" not in UP and "REFERENCES nexoro.tenants" not in UP


def test_the_temporary_grants_are_revoked_the_revision_follows_ap1_and_rollback_refuses_data() -> (
    None
):
    for text in (
        "GRANT USAGE ON SCHEMA nexoro_sec TO nexoro_owner",
        "REVOKE USAGE ON SCHEMA nexoro_sec FROM nexoro_owner",
        "GRANT EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() TO nexoro_owner",
        "REVOKE EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() FROM nexoro_owner",
    ):
        assert UP.count(text) == 1, text
    assert sql.DOWN_REVISION == AP1 and sql.REVISION == "ev1_0001" and len(sql.REVISION) <= 32
    assert "CASCADE" not in DOWN and DOWN.index("NO FORCE ROW LEVEL SECURITY") < DOWN.index(
        "RAISE EXCEPTION"
    ) < DOWN.index("DROP TABLE")
    source = (BACKEND_DIR / "alembic" / "versions" / "ev1_0001_evaluations.py").read_text("utf-8")
    assert source.count("op.execute(") == 2 and "sa.text" not in source


@pytest.fixture
def db() -> FakeDatabase:
    return FakeDatabase()


@pytest.fixture
def repo(db: FakeDatabase) -> pg.PostgresEvaluationRepository:
    signer = TenantContextSigner(ContextKey("k-1", SECRET), lambda: NOW)
    return pg.PostgresEvaluationRepository(db, signer)  # type: ignore[arg-type]


def row(tenant: Any = TENANT, **changes: Any) -> tuple[Any, ...]:
    values: dict[str, Any] = {
        "id": uuid4(), "tenant_id": tenant, "task_id": TASK, "agent_id": None, "profile": "default",
        "config_digest": "d" * 64, "threshold": 80, "verdict": "pass", "score": 100,
        "criteria": [{"name": "efficiency", "source": "rule", "passed": True, "score": 1.0, "weight": 1, "hard": False, "code": "ok"}],
        "config": {"threshold": 80}, "metrics": {"attempts": 1}, "created_by": USER, "created_at": STAMP, **changes,
    }  # fmt: skip
    return tuple(values[c] for c in pg._COLUMNS)


def new() -> Evaluation:
    return Evaluation(
        id=uuid4(), tenant_id=OTHER_TENANT, task_id=TASK, agent_id=None, profile="default",
        config_digest="d" * 64, threshold=80, verdict=Verdict.PASS, score=100,
        criteria=[CriterionResult(name="efficiency", source="rule", passed=True, score=1.0, weight=1, hard=False, code="ok")],
        config={"threshold": 80}, metrics={"attempts": 1}, created_by=uuid4(), created_at=STAMP,
    )  # fmt: skip


def test_an_insert_binds_the_callers_tenant_and_identity_never_the_models(
    repo: pg.PostgresEvaluationRepository, db: FakeDatabase
) -> None:
    db.script[pg._INSERT] = [row()]
    stored = repo.insert(principal(), new())
    assert stored.tenant_id == TENANT
    text, params = next(c for c in db.statements() if c[0] == pg._INSERT)
    assert (
        text.count("%s") == 13
        and params[1] == TENANT
        and params[-1] == USER
        and params[1] != OTHER_TENANT
    )
    assert all(isinstance(params[i], Jsonb) for i in (9, 10, 11))
    assert "UPDATE" not in text and db.begun == 1 and db.committed == 1


def test_reads_name_the_tenant_and_a_duplicate_is_a_conflict(
    repo: pg.PostgresEvaluationRepository, db: FakeDatabase
) -> None:
    some = uuid4()
    assert (
        repo.find(principal(), TASK, "default", "d" * 64) is None
        and repo.get(principal(), some) is None
    )
    repo.list(principal(), task_id=TASK, agent_id=None, verdict=Verdict.FAIL, limit=5)
    for _, params in db.statements():
        assert params[0] == TENANT
    assert db.statements()[-1][1] == (TENANT, TASK, "fail", 5)
    db.script[pg._INSERT] = error(IntegrityError, "23505")
    with pytest.raises(ConflictError):
        repo.insert(principal(), new())


def test_a_row_of_another_tenant_is_never_served(
    repo: pg.PostgresEvaluationRepository, db: FakeDatabase
) -> None:
    db.script[pg._GET] = [row(tenant=OTHER_TENANT)]
    with pytest.raises(Exception, match="service unavailable"):
        repo.get(principal(), uuid4())
