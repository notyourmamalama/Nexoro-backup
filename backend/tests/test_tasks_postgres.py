# ruff: noqa: E501
"""PostgreSQL task repository (offline), against a scripted fake database.

Proves what the repository asks of the database, in what order, in how many transactions and under
which signed tenant context, and how it reads the answers. It is NOT evidence about the real server:
``SKIP LOCKED`` behaviour, row-level security, constraints and the lifecycle CHECKs it relies on are
reviewed in ``test_tasks_sql.py`` and need the first live run (not done: nothing is applied).
"""

from typing import Any
from uuid import UUID, uuid4

import pytest
from psycopg.types.json import Jsonb
from sqlalchemy.exc import IntegrityError, OperationalError

from app.core.security.contracts import TenantNotFoundError
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.db import tenant_tx
from app.db.principal_context import ContextKey
from app.db.tenant_context import TenantContextSigner, verify_tenant_token
from app.skills.errors import ConflictError
from app.tasks import postgres as pg
from app.tasks.models import Origin, StepStatus, TaskStatus
from app.tasks.repository import NewStep, NewTask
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

AGENT = uuid4()


@pytest.fixture
def db() -> FakeDatabase:
    return FakeDatabase()


@pytest.fixture
def repo(db: FakeDatabase) -> pg.PostgresTaskRepository:
    signer = TenantContextSigner(ContextKey("k-1", SECRET), lambda: NOW)
    return pg.PostgresTaskRepository(db, signer)  # type: ignore[arg-type]


def task_row(tenant: UUID = TENANT, **changes: Any) -> tuple[Any, ...]:
    values: dict[str, Any] = {
        "id": uuid4(),
        "tenant_id": tenant,
        "title": "job",
        "description": "",
        "input": {},
        "output": None,
        "status": "queued",
        "priority": 50,
        "agent_id": AGENT,
        "agent_version": 1,
        "skill_id": None,
        "skill_version": None,
        "subject_ref": None,
        "conversation_id": None,
        "parent_task_id": None,
        "delegated_by_agent_id": None,
        "depth": 0,
        "origin": "api",
        "attempts": 0,
        "max_attempts": 3,
        "tool_scope": [],
        "available_at": None,
        "claimed_by": None,
        "claim_expires_at": None,
        "error_code": None,
        "error_message": None,
        "idempotency_key": None,
        "request_hash": None,
        "created_by": USER,
        "created_at": STAMP,
        "updated_at": STAMP,
        "started_at": None,
        "completed_at": None,
        **changes,
    }
    return tuple(values[c] for c in pg._TASK_COLUMNS)


def step_row(tenant: UUID = TENANT, **changes: Any) -> tuple[Any, ...]:
    values: dict[str, Any] = {
        "id": uuid4(),
        "tenant_id": tenant,
        "task_id": uuid4(),
        "step_order": 1,
        "title": "s",
        "agent_id": None,
        "input": {},
        "output": None,
        "status": "running",
        "error_code": None,
        "error_message": None,
        "created_at": STAMP,
        "started_at": STAMP,
        "completed_at": None,
        **changes,
    }
    return tuple(values[c] for c in pg._STEP_COLUMNS)


def new_task(**changes: Any) -> NewTask:
    values: dict[str, Any] = {
        "id": uuid4(),
        "title": "job",
        "description": "",
        "input": {"a": 1},
        "priority": 50,
        "status": TaskStatus.QUEUED,
        "agent_id": AGENT,
        "skill_id": None,
        "skill_version": None,
        "subject_ref": None,
        "conversation_id": None,
        "parent_task_id": None,
        "delegated_by_agent_id": None,
        "depth": 0,
        "origin": Origin.API,
        "max_attempts": 3,
        "tool_scope": ["gmail.search_messages"],
        "idempotency_key": None,
        "request_hash": None,
        **changes,
    }
    return NewTask(**values)


def events(db: FakeDatabase) -> list[tuple[Any, ...]]:
    return [p for s, p in db.statements() if s == pg._INSERT_EVENT]


def event_types(db: FakeDatabase) -> list[str]:
    return [p[2] for p in events(db)]


# ------------------------------------------------------------------ one signed transaction per call


def test_each_call_is_one_transaction_signed_for_the_verified_user_and_tenant(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    repo.list_tasks(principal(), status=None, agent_id=None, parent_task_id=None, limit=5)
    assert [c[0] for c in db.calls][:2] == [tenant_tx._TXID, tenant_tx._SET_CONTEXT]
    assert verify_tenant_token(db.tokens[0], db.keys, txid=101, now=NOW) == (USER, TENANT)
    assert db.begun == 1 and db.committed == 1
    repo.get_task(principal(), uuid4())
    assert db.begun == 2 and db.txid == 102


def test_every_read_and_write_names_the_callers_tenant_first(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    some = uuid4()
    repo.get_task(principal(), some)
    repo.find_by_key(principal(), "k")
    repo.list_tasks(
        principal(), status=TaskStatus.QUEUED, agent_id=AGENT, parent_task_id=some, limit=5
    )
    repo.list_steps(principal(), some)
    repo.list_events(principal(), some, after_seq=0, limit=5)
    repo.assign(principal(), some, AGENT)
    repo.cancel_tree(principal(), some, None)
    repo.finish(
        principal(),
        some,
        attempt=1,
        worker="w",
        new=TaskStatus.FAILED,
        output=None,
        error_code="x",
        error_message="m",
        retry_in=None,
    )
    for _, params in db.statements():
        assert params[0] == TENANT or TENANT in params


# ------------------------------------------------------------------ create


def test_insert_binds_every_value_and_the_tenant_and_author_come_from_the_principal(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    hostile = "x'; DROP TABLE y; --"
    db.script[pg._INSERT_TASK] = [task_row(title=hostile)]
    new = new_task(title=hostile)
    stored = repo.insert_task(principal(), new, [NewStep(uuid4(), 1, "s", None, {"i": 1})])
    assert stored.tenant_id == TENANT
    insert = next((s, p) for s, p in db.statements() if s == pg._INSERT_TASK)
    assert "DROP" not in insert[0] and insert[0].count("%s") == 22
    assert insert[1][1] == TENANT and insert[1][-1] == USER and insert[1][2] == hostile
    assert isinstance(insert[1][4], Jsonb)
    assert insert[1][-4] == ["gmail.search_messages"]  # the declared scope is bound, never inlined
    assert db.begun == 1 and db.committed == 1  # the task, its steps and its events: one commit


def test_a_queued_task_writes_created_assigned_queued_in_the_same_transaction(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    db.script[pg._INSERT_TASK] = [task_row()]
    repo.insert_task(principal(), new_task(), [])
    assert event_types(db) == ["task.created", "task.assigned", "task.queued"]
    assert all(p[0] == TENANT and p[4] == USER for p in events(db))
    pending = FakeDatabase()
    pending.script[pg._INSERT_TASK] = [task_row(status="pending", agent_id=None)]
    signer = TenantContextSigner(ContextKey("k-1", SECRET), lambda: NOW)
    pg.PostgresTaskRepository(pending, signer).insert_task(  # type: ignore[arg-type]
        principal(), new_task(status=TaskStatus.PENDING, agent_id=None), []
    )
    assert event_types(pending) == ["task.created"]


def test_a_child_task_also_records_the_delegation_on_its_parent(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    parent, delegator = uuid4(), uuid4()
    db.script[pg._INSERT_TASK] = [task_row(parent_task_id=parent, depth=1)]
    child = new_task(
        parent_task_id=parent, delegated_by_agent_id=delegator, depth=1, origin=Origin.DELEGATION
    )
    repo.insert_task(principal(), child, [])
    delegated = events(db)[-1]
    assert (delegated[1], delegated[2], delegated[3]) == (parent, "task.delegated", delegator)
    assert delegated[5].obj == {"child_task_id": str(child.id), "to_agent_id": str(AGENT)}


def test_a_reused_key_is_a_conflict_a_missing_reference_is_not_found_and_driver_text_never_leaks(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    db.script[pg._INSERT_TASK] = error(IntegrityError, "23505")
    with pytest.raises(ConflictError):
        repo.insert_task(principal(), new_task(idempotency_key="k"), [])
    db.script[pg._INSERT_TASK] = error(IntegrityError, "23503")
    with pytest.raises(TenantNotFoundError):
        repo.insert_task(principal(), new_task(), [])
    db.script[pg._INSERT_TASK] = error(OperationalError, "08006")
    with pytest.raises(InfrastructureUnavailableError) as raised:
        repo.insert_task(principal(), new_task(), [])
    assert raised.value.reason is InfrastructureReason.DATABASE
    assert "secret" not in str(raised.value) and "hunter2" not in repr(raised.value)


# ------------------------------------------------------------------ claiming


def test_claiming_is_one_update_over_a_skip_locked_subselect_ordered_by_priority(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    db.script[pg._CLAIM] = [task_row(status="running", attempts=1, claimed_by="w1")]
    claimed = repo.claim_next(principal(), "w1", 60)
    assert claimed is not None and claimed.attempts == 1
    [(sql, params)] = [c for c in db.statements() if c[0] == pg._CLAIM]
    assert "FOR UPDATE SKIP LOCKED LIMIT 1" in sql and sql.count("SELECT id FROM") == 1
    assert "ORDER BY priority DESC, created_at, id" in sql
    assert "attempts = attempts + 1" in sql and "status = 'queued'" in sql
    assert "status = 'retrying' AND available_at <= pg_catalog.now()" in sql
    assert params == (
        "w1",
        60.0,
        TENANT,
        TENANT,
        20,
    )  # the lease is a duration; time is the database's
    assert event_types(db) == ["task.started"] and events(db)[0][5].obj == {"attempt": "1"}


def test_nothing_to_claim_writes_no_event(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    assert repo.claim_next(principal(), "w1", 60) is None
    assert events(db) == []


def test_lapsed_claims_become_retrying_or_failed_and_their_steps_are_settled(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    retry = task_row(status="retrying", attempts=1)
    final = task_row(status="failed", attempts=3, completed_at=STAMP)
    db.script[pg._EXPIRE] = [retry, final]
    expired = repo.expire_leases(principal())
    assert [t.status for t in expired] == [TaskStatus.RETRYING, TaskStatus.FAILED]
    [(sql, params)] = [c for c in db.statements() if c[0] == pg._EXPIRE]
    assert "status = 'running' AND claim_expires_at < pg_catalog.now()" in sql
    assert params == ("lease_expired", TENANT)
    assert event_types(db) == ["task.retrying", "task.failed"]
    sql_run = [s for s, _ in db.statements()]
    assert pg._STEPS_RESUME in sql_run and pg._STEPS_CLOSE in sql_run


# ------------------------------------------------------------------ fenced results


def finish(repo: pg.PostgresTaskRepository, **kw: Any) -> Any:
    args: dict[str, Any] = {
        "attempt": 2,
        "worker": "w1",
        "new": TaskStatus.COMPLETED,
        "output": {"r": 1},
        "error_code": None,
        "error_message": None,
        "retry_in": None,
    }
    return repo.finish(principal(), uuid4(), **{**args, **kw})


def test_a_result_is_a_compare_and_set_on_status_attempt_and_worker(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    db.script[pg._FINISH[TaskStatus.COMPLETED]] = [task_row(status="completed", completed_at=STAMP)]
    done = finish(repo)
    assert done.status is TaskStatus.COMPLETED
    sql, params = next(c for c in db.statements() if c[0] == pg._FINISH[TaskStatus.COMPLETED])
    assert "status = 'running' AND attempts = %s AND claimed_by = %s" in sql
    assert params[1] == TENANT and params[3:] == (2, "w1") and isinstance(params[0], Jsonb)
    assert "claimed_by = NULL, claim_expires_at = NULL" in sql
    assert event_types(db) == ["task.completed"]


def test_a_stale_or_cancelled_claim_matches_no_row_and_writes_nothing_else(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    assert finish(repo) is None  # the database answered with no row
    assert events(db) == []
    assert pg._STEPS_RESUME not in [s for s, _ in db.statements()]


@pytest.mark.parametrize(
    ("new", "kwargs", "values", "kind", "settles"),
    [
        (
            TaskStatus.FAILED,
            {"error_code": "x", "error_message": "m"},
            ("x", "m"),
            "task.failed",
            pg._STEPS_CLOSE,
        ),
        (
            TaskStatus.RETRYING,
            {"error_code": "x", "error_message": "m", "retry_in": 30},
            ("x", "m", 30.0),
            "task.retrying",
            pg._STEPS_RESUME,
        ),
    ],
)
def test_failure_and_retry_use_their_own_statement_and_settle_the_steps(
    repo: pg.PostgresTaskRepository,
    db: FakeDatabase,
    new: TaskStatus,
    kwargs: dict[str, Any],
    values: tuple[Any, ...],
    kind: str,
    settles: str,
) -> None:
    db.script[pg._FINISH[new]] = [task_row(status=new.value)]
    finish(repo, new=new, output=None, **kwargs)
    sql, params = next(c for c in db.statements() if c[0] == pg._FINISH[new])
    assert params[: len(values)] == values and params[-2:] == (2, "w1") and params[-4] == TENANT
    assert event_types(db) == [kind] and settles in [s for s, _ in db.statements()]
    if new is TaskStatus.RETRYING:
        assert "available_at = pg_catalog.now() + pg_catalog.make_interval(secs => %s)" in sql


def test_a_step_moves_only_while_its_task_is_running_under_that_claim(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    task_id, step_id = uuid4(), uuid4()
    db.script[pg._MOVE_STEP] = [
        step_row(id=step_id, task_id=task_id, status="completed", completed_at=STAMP)
    ]
    moved = repo.move_step(
        principal(),
        task_id,
        step_id,
        attempt=2,
        worker="w1",
        expected=StepStatus.RUNNING,
        new=StepStatus.COMPLETED,
        output={"o": 1},
        error_code=None,
        error_message=None,
    )
    assert moved is not None and moved.status is StepStatus.COMPLETED
    sql, params = next(c for c in db.statements() if c[0] == pg._MOVE_STEP)
    assert "t.status = 'running' AND t.attempts = %s AND t.claimed_by = %s" in sql
    assert params[6:] == (TENANT, task_id, step_id, "running", 2, "w1")
    assert event_types(db) == ["step.completed"]
    db.script[pg._MOVE_STEP] = []
    assert (
        repo.move_step(
            principal(),
            task_id,
            step_id,
            attempt=1,
            worker="w0",
            expected=StepStatus.RUNNING,
            new=StepStatus.COMPLETED,
            output=None,
            error_code=None,
            error_message=None,
        )
        is None
    )
    assert event_types(db) == ["step.completed"]  # the refused move left no event


# ------------------------------------------------------------------ assign and cancel


def test_assign_locks_the_row_then_updates_only_assignable_states_and_queues_a_pending_task(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    db.script[pg._LOCK_TASK] = [("pending", None)]
    db.script[pg._ASSIGN] = [task_row()]
    repo.assign(principal(), uuid4(), AGENT)
    order = [s for s, _ in db.statements()]
    assert order.index(pg._LOCK_TASK) < order.index(pg._ASSIGN)
    assert "FOR UPDATE" in pg._LOCK_TASK
    assert "status IN ('pending', 'queued', 'retrying')" in pg._ASSIGN
    assert event_types(db) == ["task.assigned", "task.queued"]


def test_reassigning_a_queued_task_records_only_the_assignment(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    db.script[pg._LOCK_TASK] = [("queued", uuid4())]
    db.script[pg._ASSIGN] = [task_row()]
    repo.assign(principal(), uuid4(), AGENT)
    assert event_types(db) == ["task.assigned"]
    assert "previous_agent_id" in events(db)[0][5].obj


def test_assigning_a_missing_or_running_task_changes_and_records_nothing(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    assert repo.assign(principal(), uuid4(), AGENT) is None  # nothing locked
    db.script[pg._LOCK_TASK] = [("running", AGENT)]
    assert repo.assign(principal(), uuid4(), AGENT) is None  # the guarded UPDATE found no row
    assert events(db) == []


def test_cancel_walks_the_tree_in_one_statement_and_closes_every_open_step(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    root, child = (
        task_row(status="cancelled", completed_at=STAMP),
        task_row(status="cancelled", completed_at=STAMP),
    )
    db.script[pg._CANCEL] = [root, child]
    cancelled = repo.cancel_tree(principal(), uuid4(), "dup")
    assert len(cancelled) == 2
    [(sql, params)] = [c for c in db.statements() if c[0] == pg._CANCEL]
    assert (
        sql.startswith("WITH RECURSIVE tree")
        and "status NOT IN ('completed', 'failed', 'cancelled')" in sql
    )
    assert params[0] == TENANT and params.count(TENANT) == 3
    assert [s for s, _ in db.statements()].count(pg._STEPS_CLOSE) == 2
    assert event_types(db) == ["task.cancelled", "task.cancelled"]
    assert events(db)[0][5].obj == {"reason": "dup"}


# ------------------------------------------------------------------ reading answers


def test_a_row_of_another_tenant_or_with_invalid_data_is_never_served(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    some = uuid4()
    db.script[pg._GET_TASK] = [task_row(tenant=OTHER_TENANT)]
    with pytest.raises(InfrastructureUnavailableError):
        repo.get_task(principal(), some)
    db.script[pg._GET_TASK] = [task_row(status="exploded")]
    with pytest.raises(InfrastructureUnavailableError):
        repo.get_task(principal(), some)
    db.script[pg._GET_TASK] = [task_row(), task_row()]  # the key is unique: two rows is corrupt
    with pytest.raises(InfrastructureUnavailableError):
        repo.get_task(principal(), some)


def test_listing_builds_fixed_filters_with_bound_values(
    repo: pg.PostgresTaskRepository, db: FakeDatabase
) -> None:
    parent = uuid4()
    repo.list_tasks(
        principal(), status=TaskStatus.QUEUED, agent_id=AGENT, parent_task_id=parent, limit=7
    )
    [(sql, params)] = db.statements()
    assert "tenant_id = %s AND status = %s AND agent_id = %s AND parent_task_id = %s" in sql
    assert params == (TENANT, "queued", AGENT, parent, 7)
    assert "ORDER BY created_at DESC, id DESC LIMIT %s" in sql
