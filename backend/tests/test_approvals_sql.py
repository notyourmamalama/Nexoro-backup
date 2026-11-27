# ruff: noqa: E501, S608
"""Migration ap1_0001 and the PostgreSQL approval methods (offline: SQL text and a scripted fake
database). No live evidence; nothing is applied."""

import re
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from psycopg.types.json import Jsonb
from sqlalchemy.exc import IntegrityError

from app.connectors.sql import REVISION as _CN1  # noqa: F401 - the prerequisite chain exists
from app.db.names import APP_ROLE
from app.db.principal_context import ContextKey
from app.db.tenant_context import TenantContextSigner
from app.skills.errors import ConflictError
from app.tasks import approval_sql as sql
from app.tasks import postgres as pg
from app.tasks.models import ApprovalStatus, TaskStatus
from app.tasks.repository import NewApproval
from app.tasks.scope_sql import REVISION as TSK2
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
AGENT = uuid4()
DECIDER = UUID("00000000-0000-4000-8000-0000000007a1")


# ---------------------------------------------------------------------------- the migration


def grants(table: str) -> dict[str, str]:
    found = re.findall(rf"GRANT (\w+)(?: \(([^)]*)\))? ON TABLE {re.escape(table)} TO (\w+)", UP)
    assert {g[2] for g in found} == {APP_ROLE}
    return {g[0]: g[1] for g in found}


def test_forced_rls_exact_grants_and_tenant_policies_for_the_new_table() -> None:
    table = sql.APPROVALS
    assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY" in UP
    assert f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY" in UP
    assert f"REVOKE ALL ON TABLE {table} FROM PUBLIC, anon, authenticated, service_role" in UP
    g = grants(table)
    assert list(g) == ["SELECT", "INSERT", "UPDATE"]  # approvals are history: no DELETE
    assert g["UPDATE"] == "status, decided_by, decided_at, decision_reason, consumed_at"
    for fixed in (
        "payload",
        "payload_digest",
        "requested_by",
        "task_id",
        "agent_id",
        "connection_id",
        "tool_id",
        "expires_at",
    ):
        assert fixed not in g["UPDATE"]  # what was approved can never be edited
    assert (
        "decided_by" not in g["INSERT"]
        and "status" not in g["INSERT"]
        and "consumed_at" not in g["INSERT"]
    )
    policies = re.findall(
        r"CREATE POLICY (\w+) ON ([\w.]+) AS PERMISSIVE FOR (\w+) TO (\w+) (.*)", UP
    )
    assert [p[2] for p in policies] == ["SELECT", "INSERT", "UPDATE"]
    assert all(p[3] == APP_ROLE and CONTEXT in p[4] for p in policies) and "FOR DELETE" not in UP
    assert "ap1 invariant" in UP and re.search(r"'DELETE'\)\s+IS DISTINCT FROM FALSE", UP)


def test_the_binding_the_digest_the_separation_and_single_use_are_database_rules() -> None:
    for rule in (
        "CHECK (decided_by IS NULL OR decided_by <> requested_by)",
        "CHECK ((decided_by IS NULL) = (decided_at IS NULL))",
        "CHECK (status NOT IN ('approved', 'rejected', 'consumed') OR decided_by IS NOT NULL)",
        "CHECK ((status = 'consumed') = (consumed_at IS NOT NULL))",
        "CHECK (expires_at > created_at)",
        "payload_digest ~ '^[0-9a-f]{64}$'",
        "CHECK (status IN ('pending', 'approved', 'rejected', 'consumed', 'expired', 'revoked'))",
    ):
        assert rule in UP, rule
    index = next(s.sql for s in sql.upgrade_statements() if "approvals_open_payload" in s.sql)
    assert "CREATE UNIQUE INDEX" in index and "(tenant_id, task_id, payload_digest)" in index
    assert (
        "WHERE status IN ('pending', 'approved', 'rejected')" in index
    )  # consumed, expired, revoked leave it
    for fk in (
        "FOREIGN KEY (task_id, tenant_id) REFERENCES nexoro.tasks (id, tenant_id)",
        "FOREIGN KEY (step_id, task_id, tenant_id) REFERENCES nexoro.task_steps (id, task_id, tenant_id)",
        "FOREIGN KEY (agent_id, tenant_id) REFERENCES nexoro.agents (id, tenant_id)",
        "FOREIGN KEY (connection_id, tenant_id) REFERENCES nexoro.connections (id, tenant_id)",
    ):
        assert fk in UP, fk
    assert "ON DELETE CASCADE" not in UP and "REFERENCES nexoro.tenants" not in UP


def test_the_task_tables_change_only_as_far_as_the_lifecycle_needs() -> None:
    assert "'awaiting_approval'" in UP and "tasks_status_check" in UP
    assert (
        "CHECK (status NOT IN ('queued', 'running', 'retrying', 'awaiting_approval') OR agent_id IS NOT NULL)"
        in UP
    )
    for event in (
        "task.awaiting_approval",
        "approval.requested",
        "approval.approved",
        "approval.rejected",
        "approval.consumed",
        "approval.expired",
        "approval.revoked",
    ):
        assert f"'{event}'" in UP
    assert (
        "'task.created'" in UP and "'step.failed'" in UP
    )  # the earlier types are all still allowed
    assert f"GRANT UPDATE (max_attempts) ON TABLE nexoro.tasks TO {APP_ROLE}" in UP
    assert "UNIQUE (id, task_id, tenant_id)" in UP
    assert UP.count("GRANT UPDATE (max_attempts)") == 1 and "GRANT DELETE" not in UP
    assert (
        "tool_scope" in UP.split("ap1 invariant")[0]
    )  # the tasks boundary is re-asserted with the scope column


def test_the_temporary_grants_are_revoked_the_revision_follows_tsk2_and_rollback_is_safe() -> None:
    for text in (
        "GRANT USAGE ON SCHEMA nexoro_sec TO nexoro_owner",
        "REVOKE USAGE ON SCHEMA nexoro_sec FROM nexoro_owner",
        "GRANT EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() TO nexoro_owner",
        "REVOKE EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() FROM nexoro_owner",
    ):
        assert UP.count(text) == 1, text
    assert sql.DOWN_REVISION == TSK2 and sql.REVISION == "ap1_0001" and len(sql.REVISION) <= 32
    assert "CASCADE" not in DOWN
    assert (
        DOWN.index("NO FORCE ROW LEVEL SECURITY")
        < DOWN.index("RAISE EXCEPTION")
        < DOWN.index("DROP TABLE nexoro.approvals")
    )
    assert (
        "awaiting_approval" in DOWN.split("RAISE EXCEPTION")[0]
        and "approval.revoked" in DOWN.split("RAISE EXCEPTION")[0]
    )
    assert (
        DOWN.count("FORCE ROW LEVEL SECURITY") == DOWN.count("NO FORCE ROW LEVEL SECURITY") + 2
    )  # restored for tasks and events
    assert DOWN.rstrip().endswith("FORCE ROW LEVEL SECURITY\nRESET ROLE")
    source = (BACKEND_DIR / "alembic" / "versions" / "ap1_0001_approvals.py").read_text("utf-8")
    assert source.count("op.execute(") == 2 and "sa.text" not in source


# ---------------------------------------------------------------------------- the PostgreSQL methods


@pytest.fixture
def db() -> FakeDatabase:
    return FakeDatabase()


@pytest.fixture
def repo(db: FakeDatabase) -> pg.PostgresTaskRepository:
    signer = TenantContextSigner(ContextKey("k-1", SECRET), lambda: NOW)
    return pg.PostgresTaskRepository(db, signer)  # type: ignore[arg-type]


def approval_row(tenant: UUID = TENANT, **changes: Any) -> tuple[Any, ...]:
    values: dict[str, Any] = {
        "id": uuid4(), "tenant_id": tenant, "task_id": TASK, "step_id": None, "agent_id": AGENT,
        "tool_id": "gmail.create_draft", "tool_version": 1, "connection_id": uuid4(),
        "payload": {"x": 1}, "payload_digest": "d" * 64, "status": "pending", "requested_by": USER,
        "decided_by": None, "decided_at": None, "decision_reason": None, "consumed_at": None,
        "expires_at": STAMP, "created_at": STAMP, **changes,
    }  # fmt: skip
    return tuple(values[c] for c in pg._APPROVAL_COLUMNS)


def task_row() -> tuple[Any, ...]:
    from tests.test_tasks_postgres import task_row as build

    return build(status="running")


def new_approval() -> NewApproval:
    return NewApproval(None, AGENT, "gmail.create_draft", 1, uuid4(), {"x": 1}, "d" * 64, 86_400)


def events(db: FakeDatabase) -> list[str]:
    return [p[2] for s, p in db.statements() if s == pg._INSERT_EVENT]


def test_a_request_is_one_guarded_insert_with_its_event_in_the_same_transaction(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    db.script[pg._GET_TASK] = [task_row()]
    db.script[pg._INSERT_APPROVAL] = [approval_row()]
    asked = repo.request_approval(principal(), TASK, new_approval())
    assert asked is not None and asked[1] is True and asked[0].status is ApprovalStatus.PENDING
    sql_text, params = next(c for c in db.statements() if c[0] == pg._INSERT_APPROVAL)
    assert (
        "ON CONFLICT (tenant_id, task_id, payload_digest) WHERE status IN ('pending', 'approved', 'rejected') DO NOTHING"
        in sql_text
    )
    assert (
        params[1] == TENANT
        and params[10] == USER
        and isinstance(params[8], Jsonb)
        and params[-1] == 86_400.0
    )
    assert events(db) == ["approval.requested"] and db.begun == 1 and db.committed == 1
    assert pg._EXPIRE_APPROVALS in [s for s, _ in db.statements()]  # lapsed ones are settled first


def test_an_existing_open_request_is_returned_instead_of_a_second_one(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    db.script[pg._GET_TASK] = [task_row()]
    db.script[pg._FIND_OPEN_APPROVAL] = [
        approval_row(status="rejected")
    ]  # the insert found a conflict
    asked = repo.request_approval(principal(), TASK, new_approval())
    assert asked is not None and asked[1] is False and asked[0].status is ApprovalStatus.REJECTED
    assert events(db) == []  # nothing new happened


def test_consumption_is_a_single_guarded_update_on_status_digest_and_expiry(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    assert repo.consume_approval(principal(), TASK, "d" * 64) is None
    db.script[pg._CONSUME_APPROVAL] = [
        approval_row(status="consumed", decided_by=DECIDER, decided_at=STAMP, consumed_at=STAMP)
    ]
    used = repo.consume_approval(principal(), TASK, "d" * 64)
    assert used is not None and used.status is ApprovalStatus.CONSUMED
    text, params = next(c for c in db.statements() if c[0] == pg._CONSUME_APPROVAL)
    assert "status = 'approved' AND expires_at > pg_catalog.now()" in text and params == (
        TENANT,
        TASK,
        "d" * 64,
    )
    assert events(db) == ["approval.consumed"]  # and only the successful one wrote an event


def test_deciding_is_guarded_requeues_or_fails_the_waiting_task_and_records_both(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    aid = uuid4()
    approved = approval_row(id=aid, status="approved", decided_by=DECIDER, decided_at=STAMP)
    db.script[pg._DECIDE_APPROVAL] = [approved]
    db.script[pg._LOCK_TASK_ATTEMPTS] = [(TaskStatus.AWAITING_APPROVAL.value, 1, 3)]
    db.script[pg._REQUEUE_AFTER_APPROVAL] = [task_row()]
    decided = repo.decide_approval(principal(), aid, approve=True, reason="ok")
    assert decided is not None
    text, params = next(c for c in db.statements() if c[0] == pg._DECIDE_APPROVAL)
    assert "status = 'pending' AND expires_at > pg_catalog.now()" in text
    assert params == ("approved", USER, "ok", TENANT, aid)
    assert (
        next(c for c in db.statements() if c[0] == pg._REQUEUE_AFTER_APPROVAL)[1][0] == 4
    )  # one more attempt
    assert events(db) == ["approval.approved", "task.queued"]


def test_a_rejection_fails_the_task_and_an_exhausted_one_does_not_requeue(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    aid = uuid4()
    db.script[pg._DECIDE_APPROVAL] = [
        approval_row(id=aid, status="rejected", decided_by=DECIDER, decided_at=STAMP)
    ]
    db.script[pg._LOCK_TASK_ATTEMPTS] = [(TaskStatus.AWAITING_APPROVAL.value, 1, 3)]
    db.script[pg._FAIL_WAITING] = [task_row()]
    repo.decide_approval(principal(), aid, approve=False, reason=None)
    assert [p[0] for s, p in db.statements() if s == pg._FAIL_WAITING] == ["approval_rejected"]
    assert pg._REQUEUE_AFTER_APPROVAL not in [s for s, _ in db.statements()]
    db.calls.clear()
    db.script[pg._DECIDE_APPROVAL] = [
        approval_row(id=aid, status="approved", decided_by=DECIDER, decided_at=STAMP)
    ]
    db.script[pg._LOCK_TASK_ATTEMPTS] = [(TaskStatus.AWAITING_APPROVAL.value, 10, 10)]
    repo.decide_approval(principal(), aid, approve=True, reason=None)
    assert [p[0] for s, p in db.statements() if s == pg._FAIL_WAITING] == ["attempts_exhausted"]
    assert pg._REQUEUE_AFTER_APPROVAL not in [s for s, _ in db.statements()]


def test_a_decision_with_no_match_writes_nothing_and_a_self_decision_is_a_conflict(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    assert (
        repo.decide_approval(principal(), uuid4(), approve=True, reason=None) is None
    )  # not pending, or expired
    assert events(db) == []
    db.script[pg._DECIDE_APPROVAL] = error(IntegrityError, "23514")  # approvals_separation
    with pytest.raises(ConflictError):
        repo.decide_approval(principal(), uuid4(), approve=True, reason=None)


def test_pausing_is_fenced_and_only_for_a_pending_approval(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    aid = uuid4()
    db.script[pg._LOCK_APPROVAL] = [(*approval_row(id=aid), False)]
    assert (
        repo.pause_for_approval(principal(), TASK, attempt=2, worker="w1", approval_id=aid) is None
    )  # the claim was lost
    assert events(db) == [] and pg._STEPS_UNSTART not in [s for s, _ in db.statements()]
    db.script[pg._PAUSE] = [task_row()]
    assert (
        repo.pause_for_approval(principal(), TASK, attempt=2, worker="w1", approval_id=aid)
        == "paused"
    )
    text, params = next(c for c in db.statements() if c[0] == pg._PAUSE)
    assert "status = 'running' AND attempts = %s AND claimed_by = %s" in text and params[-2:] == (
        2,
        "w1",
    )
    assert events(db)[-1] == "task.awaiting_approval" and pg._STEPS_UNSTART in [
        s for s, _ in db.statements()
    ]
    for status, answer in (
        ("approved", "approved"),
        ("rejected", "rejected"),
        ("expired", "stale"),
        ("consumed", "stale"),
        ("revoked", "stale"),
    ):
        db.script[pg._LOCK_APPROVAL] = [
            (
                *approval_row(
                    id=aid,
                    status=status,
                    decided_by=DECIDER,
                    decided_at=STAMP,
                    consumed_at=STAMP if status == "consumed" else None,
                ),
                False,
            )
        ]
        assert (
            repo.pause_for_approval(principal(), TASK, attempt=2, worker="w1", approval_id=aid)
            == answer
        )


def test_expiry_settles_lapsed_approvals_and_fails_the_task_waiting_on_one(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    db.script[pg._EXPIRE_APPROVALS] = [approval_row(status="expired")]
    db.script[pg._FAIL_WAITING] = [task_row()]
    assert len(repo.expire_approvals(principal())) == 1
    assert events(db) == ["approval.expired", "task.failed"]
    assert [p[0] for s, p in db.statements() if s == pg._FAIL_WAITING] == ["approval_expired"]


def test_revoking_withdraws_only_an_approved_one_and_every_read_names_the_tenant(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    aid = uuid4()
    assert repo.revoke_approval(principal(), aid) is None
    db.script[pg._REVOKE_APPROVAL] = [
        approval_row(id=aid, status="revoked", decided_by=DECIDER, decided_at=STAMP)
    ]
    assert repo.revoke_approval(principal(), aid) is not None and events(db) == ["approval.revoked"]
    assert "status = 'approved'" in pg._REVOKE_APPROVAL
    repo.get_approval(principal(), aid)
    repo.list_approvals(principal(), status=ApprovalStatus.PENDING, task_id=TASK, limit=5)
    for _, params in db.statements():
        assert params[0] == TENANT or TENANT in params


def test_rows_of_another_tenant_are_never_served(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    db.script[pg._GET_APPROVAL] = [approval_row(tenant=OTHER_TENANT)]
    with pytest.raises(Exception, match="service unavailable"):
        repo.get_approval(principal(), uuid4())
