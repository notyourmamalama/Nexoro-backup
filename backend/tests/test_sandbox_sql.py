# ruff: noqa: E501, S608
"""Migration sb1_0001 and the PostgreSQL sandbox repository (offline: SQL text and a scripted fake
database). No live evidence; nothing is applied."""

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb
from sqlalchemy.exc import IntegrityError

from app.db.names import APP_ROLE
from app.db.principal_context import ContextKey
from app.db.tenant_context import TenantContextSigner
from app.memory import postgres as mpg
from app.memory.repository import ClaimFence
from app.sandbox import postgres as pg
from app.sandbox import sql
from app.sandbox.models import Limits, SandboxStatus
from app.sandbox.repository import NewSandbox, SandboxClose
from app.skills.errors import ConflictError
from app.usage.sql import REVISION as US1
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
TASK, AGENT = uuid4(), uuid4()


def test_the_table_is_forced_rls_tenant_isolated_with_exact_grants_and_no_delete() -> None:
    table = sql.SANDBOXES
    assert (
        f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY" in UP
        and f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY" in UP
    )
    assert f"REVOKE ALL ON TABLE {table} FROM PUBLIC, anon, authenticated, service_role" in UP
    granted = re.findall(rf"GRANT (\w+)(?: \(([^)]*)\))? ON TABLE {re.escape(table)} TO (\w+)", UP)
    assert [(g[0], g[2]) for g in granted] == [
        ("SELECT", APP_ROLE),
        ("INSERT", APP_ROLE),
        ("UPDATE", APP_ROLE),
    ]  # no DELETE
    assert granted[1][1].split(", ") == list(sql.INSERT_COLUMNS) and granted[2][1].split(
        ", "
    ) == list(sql.UPDATE_COLUMNS)
    # identity and the audit trail of what ran can never be updated; only the outcome columns can
    assert not {
        "tenant_id",
        "task_id",
        "attempt",
        "worker",
        "agent_id",
        "agent_version",
        "backend",
        "isolation",
        "limits",
        "created_by",
        "opened_at",
    } & set(sql.UPDATE_COLUMNS)
    assert UP.count("sb1 invariant") >= 1 and "ON DELETE CASCADE" not in UP


def test_a_closed_row_can_no_longer_be_updated_even_by_the_application_role() -> None:
    policies = re.findall(
        rf"CREATE POLICY (\w+) ON {re.escape(sql.SANDBOXES)} AS PERMISSIVE FOR (\w+) TO (\w+) (.*)",
        UP,
    )
    assert [p[1] for p in policies] == ["SELECT", "INSERT", "UPDATE"] and all(
        p[2] == APP_ROLE for p in policies
    )
    update = next(p for p in policies if p[1] == "UPDATE")
    assert (
        f"USING ({CONTEXT} AND status = 'running')" in update[3]
        and f"WITH CHECK ({CONTEXT})" in update[3]
    )
    assert all(CONTEXT in p[3] for p in policies)


def test_attempt_uniqueness_tenant_keys_and_bounds_are_database_constraints() -> None:
    bare = re.sub(r"CONSTRAINT \w+ ", "", UP)
    for rule in (
        "UNIQUE (tenant_id, task_id, attempt)",
        "CHECK (attempt >= 1)",
        "CHECK ((status = 'running') = (closed_at IS NULL))",
        "CHECK (cleanup IN ('pending', 'done', 'failed'))",
        "CHECK (wall_ms >= 0)",
        "pg_catalog.octet_length(CAST(limits AS text)) <= 2000",
        "FOREIGN KEY (task_id, tenant_id) REFERENCES nexoro.tasks (id, tenant_id)",
        "FOREIGN KEY (agent_id, agent_version, tenant_id) REFERENCES nexoro.agent_versions (agent_id, version, tenant_id)",
    ):
        assert rule in bare, rule
    for status in (
        "running",
        "completed",
        "failed",
        "timed_out",
        "paused",
        "lost_claim",
        "abandoned",
    ):
        assert f"'{status}'" in UP
    assert {s.value for s in SandboxStatus} == set(sql.STATUSES)
    assert not re.search(
        r"password|secret|token|credential", UP, re.IGNORECASE
    )  # nothing sensitive is stored


def test_the_temporary_grants_are_revoked_the_revision_follows_us1_and_rollback_refuses_data() -> (
    None
):
    for text in (
        "GRANT USAGE ON SCHEMA nexoro_sec TO nexoro_owner",
        "REVOKE USAGE ON SCHEMA nexoro_sec FROM nexoro_owner",
        "GRANT EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() TO nexoro_owner",
        "REVOKE EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() FROM nexoro_owner",
    ):
        assert UP.count(text) == 1, text
    assert sql.DOWN_REVISION == US1 and sql.REVISION == "sb1_0001" and len(sql.REVISION) <= 32
    assert "CASCADE" not in DOWN and DOWN.index("RAISE EXCEPTION") < DOWN.index("DROP TABLE")
    source = (BACKEND_DIR / "alembic" / "versions" / "sb1_0001_sandbox_executions.py").read_text(
        "utf-8"
    )
    assert source.count("op.execute(") == 2 and "sa.text" not in source


@pytest.fixture
def db() -> FakeDatabase:
    return FakeDatabase()


@pytest.fixture
def repo(db: FakeDatabase) -> pg.PostgresSandboxRepository:
    signer = TenantContextSigner(ContextKey("k-1", SECRET), lambda: NOW)
    return pg.PostgresSandboxRepository(db, signer)  # type: ignore[arg-type]


def row(tenant: Any = TENANT, **changes: Any) -> tuple[Any, ...]:
    values: dict[str, Any] = {
        "id": uuid4(), "tenant_id": tenant, "task_id": TASK, "attempt": 1, "worker": "w1", "agent_id": AGENT,
        "agent_version": 1, "backend": "in_process", "isolation": "logical", "limits": Limits().model_dump(),
        "status": "running", "outcome_code": None, "opened_at": STAMP, "closed_at": None, "wall_ms": 0,
        "steps_run": 0, "tool_calls": 0, "denied_calls": 0, "output_bytes": 0, "cleanup": "pending",
        "created_by": USER, **changes,
    }  # fmt: skip
    return tuple(values[c] for c in pg._COLUMNS)


NEW = NewSandbox(
    task_id=TASK,
    attempt=1,
    worker="w1",
    agent_id=AGENT,
    agent_version=1,
    backend="in_process",
    isolation="logical",
    limits=Limits(),
)
FENCE = ClaimFence(task_id=TASK, worker="w1", attempt=1)
CLOSE = SandboxClose(
    status=SandboxStatus.COMPLETED,
    outcome_code=None,
    wall_ms=5,
    steps_run=2,
    tool_calls=2,
    denied_calls=0,
    output_bytes=10,
    cleanup="done",
)


def test_open_locks_the_claim_row_then_inserts_in_one_transaction_for_the_callers_tenant(
    repo: pg.PostgresSandboxRepository, db: FakeDatabase
) -> None:
    assert (
        repo.open(principal(), NEW, FENCE) is None
    )  # the claim is not the live one: nothing inserted
    assert [s for s, _ in db.statements()] == [mpg._FENCE_TASK] and db.statements()[0][1] == (
        TENANT,
        TASK,
        "w1",
        1,
    )
    db.calls.clear()
    db.script[mpg._FENCE_TASK] = [(1,)]
    db.script[pg._INSERT] = [row()]
    opened = repo.open(principal(), NEW, FENCE)
    assert (
        opened is not None and opened.tenant_id == TENANT and opened.status is SandboxStatus.RUNNING
    )
    assert (
        [s for s, _ in db.statements()] == [mpg._FENCE_TASK, pg._INSERT]
        and db.begun == 2
        and db.committed == 2
    )
    params = db.statements()[1][1]
    assert (
        params[1] == TENANT
        and params[-1] == USER
        and isinstance(params[9], Jsonb)
        and "FOR SHARE" in mpg._FENCE_TASK
    )
    db.script[pg._INSERT] = error(IntegrityError, "23505")
    with pytest.raises(ConflictError):  # the unique (tenant, task, attempt)
        repo.open(principal(), NEW, FENCE)


def test_close_only_updates_a_running_row_and_a_second_close_changes_nothing(
    repo: pg.PostgresSandboxRepository, db: FakeDatabase
) -> None:
    sid = uuid4()
    db.script[pg._CLOSE] = [
        row(
            id=sid,
            status="completed",
            closed_at=STAMP,
            wall_ms=5,
            steps_run=2,
            tool_calls=2,
            output_bytes=10,
            cleanup="done",
        )
    ]
    closed = repo.close(principal(), sid, CLOSE)
    assert closed is not None and closed.status is SandboxStatus.COMPLETED
    assert db.statements()[0][1] == ("completed", None, 5, 2, 2, 0, 10, "done", TENANT, sid)
    assert "AND status = 'running'" in pg._CLOSE and "tenant_id = %s" in pg._CLOSE
    db.script[pg._CLOSE] = []  # already closed: the guarded UPDATE finds no row
    assert repo.close(principal(), sid, CLOSE) is None


def test_reads_name_the_tenant_the_reaper_is_tenant_scoped_and_foreign_rows_are_never_served(
    repo: pg.PostgresSandboxRepository, db: FakeDatabase
) -> None:
    assert (
        repo.list_executions(principal(), TASK, 5) == [] and repo.get(principal(), uuid4()) is None
    )
    assert db.statements()[0][1] == (TENANT, TASK, 5)
    assert "ORDER BY opened_at DESC" in db.statements()[0][0]
    cutoff = datetime(2026, 11, 17, tzinfo=UTC)
    repo.reap(principal(), cutoff)
    assert db.statements()[-1] == (pg._REAP, (TENANT, cutoff)) and "status = 'running'" in pg._REAP
    db.script[pg._GET] = [row(tenant=OTHER_TENANT)]  # RLS never does this
    with pytest.raises(Exception, match="service unavailable"):
        repo.get(principal(), uuid4())
