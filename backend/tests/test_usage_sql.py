# ruff: noqa: E501, S608
"""Migration us1_0001 and the PostgreSQL usage repository (offline: SQL text and a scripted fake
database). No live evidence; nothing is applied."""

import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from app.continuity.sql import REVISION as ST1
from app.db.names import APP_ROLE
from app.db.principal_context import ContextKey
from app.db.tenant_context import TenantContextSigner
from app.memory import postgres as mpg
from app.memory.repository import ClaimFence
from app.usage import postgres as pg
from app.usage import sql
from app.usage.models import Category, UsageCreate, UsageFilter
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


def test_both_tables_are_insert_only_forced_rls_tenant_isolated_and_exactly_granted() -> None:
    for table in (sql.RECORDS, sql.ESTIMATES):
        assert (
            f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY" in UP
            and f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY" in UP
        )
        assert f"REVOKE ALL ON TABLE {table} FROM PUBLIC, anon, authenticated, service_role" in UP
        granted = re.findall(
            rf"GRANT (\w+)(?: \(([^)]*)\))? ON TABLE {re.escape(table)} TO (\w+)", UP
        )
        assert [(g[0], g[2]) for g in granted] == [
            ("SELECT", APP_ROLE),
            ("INSERT", APP_ROLE),
        ]  # no UPDATE, no DELETE: history is never rewritten
        policies = re.findall(
            rf"CREATE POLICY (\w+) ON {re.escape(table)} AS PERMISSIVE FOR (\w+) TO (\w+) (.*)", UP
        )
        assert [p[1] for p in policies] == ["SELECT", "INSERT"] and all(
            p[2] == APP_ROLE and CONTEXT in p[3] for p in policies
        )
    inserts = {
        table: cols for cols, table in re.findall(r"GRANT INSERT \(([^)]*)\) ON TABLE (\S+) TO", UP)
    }
    assert (
        inserts[sql.RECORDS].split(", ") == list(sql.RECORD_INSERT)
        and "created_at" not in sql.RECORD_INSERT
        and "seq" not in sql.ESTIMATE_INSERT
    )
    assert UP.count("us1 invariant") >= 2 and "ON DELETE CASCADE" not in UP


def test_idempotency_attribution_and_cost_rules_are_database_constraints() -> None:
    bare = re.sub(r"CONSTRAINT \w+ ", "", UP)
    for rule in (
        "UNIQUE (tenant_id, idempotency_key)",
        "CHECK ((cost_amount IS NULL) = (currency IS NULL) AND (cost_amount IS NULL) = (cost_basis IS NULL))",
        "CHECK (cost_basis = 'actual')",  # only a provider-reported charge can sit on a record
        "CHECK (cost_amount >= 0)",
        "CHECK (currency ~ '^[A-Z]{3}$')",
        "CHECK (agent_version IS NULL OR agent_id IS NOT NULL)",
        "CHECK (quantity >= 0 OR corrects_usage_id IS NOT NULL)",
        "quantity numeric(20,6) NOT NULL",
        "cost_amount numeric(24,10)",
        "FOREIGN KEY (task_id, tenant_id) REFERENCES nexoro.tasks (id, tenant_id)",
        "FOREIGN KEY (agent_id, tenant_id) REFERENCES nexoro.agents (id, tenant_id)",
        "FOREIGN KEY (agent_id, agent_version, tenant_id) REFERENCES nexoro.agent_versions (agent_id, version, tenant_id)",
        "FOREIGN KEY (corrects_usage_id, tenant_id) REFERENCES nexoro.usage_records (id, tenant_id)",
        "UNIQUE (tenant_id, usage_id, pricing_version)",
        "amount numeric(30,10) NOT NULL",
        "FOREIGN KEY (usage_id, tenant_id) REFERENCES nexoro.usage_records (id, tenant_id)",
    ):
        assert rule in bare, rule
    assert "float" not in UP.lower() and "money" not in UP.lower()  # exact decimals only


def test_the_temporary_grants_are_revoked_the_revision_follows_st1_and_rollback_refuses_data() -> (
    None
):
    for text in (
        "GRANT USAGE ON SCHEMA nexoro_sec TO nexoro_owner",
        "REVOKE USAGE ON SCHEMA nexoro_sec FROM nexoro_owner",
        "GRANT EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() TO nexoro_owner",
        "REVOKE EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() FROM nexoro_owner",
    ):
        assert UP.count(text) == 1, text
    assert sql.DOWN_REVISION == ST1 and sql.REVISION == "us1_0001" and len(sql.REVISION) <= 32
    assert "CASCADE" not in DOWN and DOWN.index("RAISE EXCEPTION") < DOWN.index("DROP TABLE")
    assert DOWN.index("DROP TABLE nexoro.usage_estimates") < DOWN.index(
        "DROP TABLE nexoro.usage_records"
    )
    source = (BACKEND_DIR / "alembic" / "versions" / "us1_0001_usage_accounting.py").read_text(
        "utf-8"
    )
    assert source.count("op.execute(") == 2 and "sa.text" not in source
    assert not re.search(
        r"invoice|subscription|stripe|payment|plan", UP, re.IGNORECASE
    )  # no billing concept


@pytest.fixture
def db() -> FakeDatabase:
    return FakeDatabase()


@pytest.fixture
def repo(db: FakeDatabase) -> pg.PostgresUsageRepository:
    signer = TenantContextSigner(ContextKey("k-1", SECRET), lambda: NOW)
    return pg.PostgresUsageRepository(db, signer)  # type: ignore[arg-type]


def row(tenant: Any = TENANT, **changes: Any) -> tuple[Any, ...]:
    values: dict[str, Any] = {
        "id": uuid4(), "tenant_id": tenant, "category": "task_execution", "resource_id": None, "provider": None,
        "quantity": Decimal(1), "unit": "attempt", "measurement": "actual", "source": "task_runner",
        "idempotency_key": "task_attempt:x:1", "occurred_at": STAMP, "task_id": TASK, "step_id": None,
        "execution_id": None, "agent_id": None, "agent_version": None, "cost_amount": None, "currency": None,
        "cost_basis": None, "corrects_usage_id": None, "provenance": {"attempt": 1}, "created_by": USER,
        "created_at": STAMP, **changes,
    }  # fmt: skip
    return tuple(values[c] for c in pg._RECORD_COLUMNS)


DATA = UsageCreate(
    category=Category.TASK_EXECUTION,
    quantity=Decimal(1),
    unit="attempt",
    source="task_runner",
    idempotency_key="task_attempt:x:1",
    task_id=TASK,
)
FENCE = ClaimFence(task_id=TASK, worker="w1", attempt=1)


def test_an_insert_binds_the_callers_tenant_and_author_and_returns_new_or_existing(
    repo: pg.PostgresUsageRepository, db: FakeDatabase
) -> None:
    db.script[pg._INSERT] = [row()]
    record, created = repo.insert(principal(), DATA, None) or (None, None)
    assert created is True and record is not None and record.tenant_id == TENANT and db.begun == 1
    text, params = db.statements()[0]
    assert (
        text == pg._INSERT
        and params[1] == TENANT
        and params[-1] == USER
        and isinstance(params[-2], Jsonb)
        and params[5] == Decimal(1)
    )
    assert (
        "ON CONFLICT (tenant_id, idempotency_key) DO NOTHING" in text
        and "UPDATE" not in text.replace("DO NOTHING", "")
    )
    db.calls.clear()
    db.script[pg._INSERT] = []  # the key exists: nothing inserted, the stored record is returned
    db.script[pg._BY_KEY] = [row(idempotency_key="task_attempt:x:1")]
    again = repo.insert(principal(), DATA, None)
    assert again is not None and again[1] is False
    assert [s for s, _ in db.statements()] == [pg._INSERT, pg._BY_KEY] and db.statements()[1][
        1
    ] == (TENANT, "task_attempt:x:1")


def test_a_fenced_insert_locks_the_claim_row_first_in_the_same_transaction_and_stops_when_it_is_gone(
    repo: pg.PostgresUsageRepository, db: FakeDatabase
) -> None:
    assert (
        repo.insert(principal(), DATA, FENCE) is None
    )  # the claim row is not there: nothing is inserted
    assert [s for s, _ in db.statements()] == [mpg._FENCE_TASK] and db.statements()[0][1] == (
        TENANT,
        TASK,
        "w1",
        1,
    )
    db.calls.clear()
    db.script[mpg._FENCE_TASK] = [(1,)]
    db.script[pg._INSERT] = [row()]
    stored = repo.insert(principal(), DATA, FENCE)
    assert stored is not None and [s for s, _ in db.statements()] == [mpg._FENCE_TASK, pg._INSERT]
    assert db.begun == 2 and db.committed == 2 and "FOR SHARE" in mpg._FENCE_TASK


def test_reads_name_the_tenant_bind_every_filter_and_never_serve_foreign_rows(
    repo: pg.PostgresUsageRepository, db: FakeDatabase
) -> None:
    flt = UsageFilter(
        task_id=TASK,
        agent_id=uuid4(),
        agent_version=2,
        category=Category.TOOL_EXECUTION,
        provider="gmail",
        since=datetime(2026, 1, 1, tzinfo=UTC),
        until=datetime(2026, 2, 1, tzinfo=UTC),
        limit=7,
    )
    assert repo.list_records(principal(), flt) == [] and repo.get(principal(), TASK) is None
    text, params = db.statements()[0]
    assert (
        params[0] == TENANT
        and params[-1] == 7
        and len(params) == 9
        and text.count("%s") == 9
        and "ORDER BY r.occurred_at DESC" in text
    )
    assert "gmail" in params and "DROP" not in text
    db.script[pg._GET] = [row(tenant=OTHER_TENANT)]  # RLS never does this
    with pytest.raises(Exception, match="service unavailable"):
        repo.get(principal(), uuid4())


def test_summaries_are_computed_by_the_database_over_a_fixed_set_of_groupings(
    repo: pg.PostgresUsageRepository, db: FakeDatabase
) -> None:
    db.script[
        "SELECT r.category, r.unit, r.provider, pg_catalog.count(*) FROM nexoro.usage_records AS r WHERE r.tenant_id = %s AND r.cost_amount IS NULL"
    ] = [("tool_execution", "call", "gmail", 1)]
    db.script["SELECT r.category, r.unit, r.provider, pg_catalog.count(*)"] = [
        ("tool_execution", "call", "gmail", 3, Decimal(3))
    ]
    db.script["SELECT r.category, r.unit, r.provider, r.currency"] = [
        ("tool_execution", "call", "gmail", "EUR", Decimal("0.5"))
    ]
    db.script["SELECT r.category, r.unit, r.provider, est.currency"] = [
        ("tool_execution", "call", "gmail", "USD", Decimal("1.5"))
    ]
    [out] = repo.summarize(principal(), UsageFilter(), ("provider",))
    assert (out.records, out.quantity, out.group, out.unpriced_records) == (
        3,
        Decimal(3),
        {"provider": "gmail"},
        1,
    )
    assert [(c.basis, c.currency, c.amount) for c in out.costs] == [
        ("actual", "EUR", Decimal("0.5")),
        ("estimated", "USD", Decimal("1.5")),
    ]  # per currency and basis, never merged
    assert len(db.statements()) == 4 and db.begun == 1  # one transaction, four aggregate queries
    for _, params in db.statements():
        assert params == (TENANT,)
    with pytest.raises(ValueError):
        repo.summarize(principal(), UsageFilter(), ("tenant_id; DROP TABLE x",))
    joined = " ".join(s for s, _ in db.statements())
    assert (
        "JOIN LATERAL" in joined and "ORDER BY e.seq DESC LIMIT 1" in joined
    )  # the newest estimate per record
