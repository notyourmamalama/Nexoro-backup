# ruff: noqa: E501, S608 - every interpolation is a module constant or a fixed fragment, never input
"""PostgreSQL task repository as ``nexoro_app`` (DECISIONS S3b, migration ``tsk1_0001``).

Each call is ONE transaction under the signed tenant context (``app.db.tenant_tx``), so a state
change, its steps and its events commit or fail together. Row-level security isolates the tenant
and every statement also names ``tenant_id``; the composite foreign keys keep agents, skill
versions, conversations and parents inside one tenant whatever the application does.

Durable queue, no new infrastructure: the task row IS the queue entry. ``claim_next`` is one
``UPDATE ... WHERE id = (SELECT ... FOR UPDATE SKIP LOCKED LIMIT 1)``, so two workers can never take
the same task: the second skips the locked row and takes the next one. Every state change is a
compare-and-set on the expected status (and, for workers, on the claim's attempt and name). All time
comes from the database clock. SQL fragments are fixed text chosen by Python branches; every value
is a bound parameter.
"""

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb
from sqlalchemy.engine import Connection, Engine

from app.core.security.contracts import TenantNotFoundError, TenantPrincipal
from app.db.tenant_context import TenantContextSigner
from app.db.tenant_tx import run_in_tenant_transaction
from app.entitlements import AGENT_LIMIT, current, serialise
from app.memory.postgres import Row, _build, _corrupt, _one, _rows  # shared row helpers
from app.sandbox.desktop import MAX_PER_CLIENT
from app.skills.errors import ConflictError
from app.tasks.models import (
    Approval,
    ApprovalStatus,
    Event,
    EventType,
    Step,
    StepStatus,
    Task,
    TaskStatus,
)
from app.tasks.repository import (
    CONTROL_EVENTS,
    LEASE_EXPIRED,
    MAX_ATTEMPTS_CAP,
    PAUSE_EXPIRED,
    WAITED_IN_VAIN,
    NewApproval,
    NewStep,
    NewTask,
    event_data,
)

_TASK_COLUMNS = (
    "id, tenant_id, title, description, input, output, status, priority, agent_id, agent_version, "
    "skill_id, skill_version, subject_ref, conversation_id, parent_task_id, "
    "delegated_by_agent_id, depth, origin, attempts, max_attempts, tool_scope, available_at, "
    "claimed_by, claim_expires_at, "
    "error_code, error_message, idempotency_key, request_hash, created_by, created_at, updated_at, "
    "started_at, completed_at"
).split(", ")
_STEP_COLUMNS = (
    "id, tenant_id, task_id, step_order, title, agent_id, input, output, status, error_code, "
    "error_message, created_at, started_at, completed_at"
).split(", ")
_EVENT_COLUMNS = "seq, tenant_id, task_id, type, agent_id, actor_id, data, created_at".split(", ")
_APPROVAL_COLUMNS = (
    "id, tenant_id, task_id, step_id, agent_id, tool_id, tool_version, connection_id, payload, "
    "payload_digest, status, requested_by, decided_by, decided_at, decision_reason, consumed_at, "
    "expires_at, created_at"
).split(", ")
APPROVAL = ", ".join(_APPROVAL_COLUMNS)
TASK, STEP, EVENT = (", ".join(c) for c in (_TASK_COLUMNS, _STEP_COLUMNS, _EVENT_COLUMNS))

_INSERT_TASK = (
    "INSERT INTO nexoro.tasks (id, tenant_id, title, description, input, status, priority, "
    "agent_id, agent_version, skill_id, skill_version, subject_ref, conversation_id, "
    "parent_task_id, delegated_by_agent_id, depth, origin, max_attempts, tool_scope, "
    f"idempotency_key, request_hash, created_by) VALUES ({', '.join(['%s'] * 22)}) RETURNING {TASK}"
)
_INSERT_STEP = (
    "INSERT INTO nexoro.task_steps (id, tenant_id, task_id, step_order, title, agent_id, input) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s)"
)
_INSERT_EVENT = (
    "INSERT INTO nexoro.task_events (tenant_id, task_id, type, agent_id, actor_id, data) "
    "VALUES (%s, %s, %s, %s, %s, %s)"
)
_GET_TASK = f"SELECT {TASK} FROM nexoro.tasks WHERE tenant_id = %s AND id = %s"
_FIND_KEY = f"SELECT {TASK} FROM nexoro.tasks WHERE tenant_id = %s AND idempotency_key = %s"
_LOCK_TASK = "SELECT status, agent_id FROM nexoro.tasks WHERE tenant_id = %s AND id = %s FOR UPDATE"
_ASSIGN = (
    "UPDATE nexoro.tasks SET agent_id = %s, agent_version = %s, "
    "status = CASE WHEN status = 'pending' THEN 'queued' ELSE status END, "
    "updated_at = pg_catalog.now() "
    "WHERE tenant_id = %s AND id = %s AND status IN ('pending', 'queued', 'retrying') "
    f"RETURNING {TASK}"
)
_LIVE_DESKTOP = "FROM nexoro.agent_desktops AS d WHERE d.state NOT IN ('closed', 'failed') "
_DESKTOP_FREE = (  # a task that needs a screen waits while its agent's desktop, or the plan's last one, is in use
    "(NOT EXISTS (SELECT 1 FROM pg_catalog.unnest(tool_scope) AS u(tool) "
    "WHERE pg_catalog.starts_with(u.tool, 'computer.')) "
    f"OR (NOT EXISTS (SELECT 1 {_LIVE_DESKTOP} AND d.agent_id = tasks.agent_id "
    "AND d.attached_task_id IS DISTINCT FROM tasks.id) "
    f"AND (SELECT count(*) {_LIVE_DESKTOP} AND d.attached_task_id IS DISTINCT FROM tasks.id) < %s)) "
)
_CLAIM = (
    "UPDATE nexoro.tasks SET status = 'running', attempts = attempts + 1, claimed_by = %s, "
    "claim_expires_at = pg_catalog.now() + pg_catalog.make_interval(secs => %s), "
    "started_at = COALESCE(started_at, pg_catalog.now()), available_at = NULL, "
    "updated_at = pg_catalog.now() "
    "WHERE tenant_id = %s AND id = ("
    "SELECT id FROM nexoro.tasks WHERE tenant_id = %s AND agent_id IS NOT NULL "
    "AND NOT nexoro_auth.tenant_suspended() AND NOT nexoro_admin.execution_stopped() "
    "AND agent_id NOT IN (SELECT a.id FROM nexoro.agents AS a WHERE a.staff_stopped) "
    "AND (status = 'queued' OR (status = 'retrying' AND available_at <= pg_catalog.now())) "
    f"AND {_DESKTOP_FREE}"
    "ORDER BY priority DESC, created_at, id FOR UPDATE SKIP LOCKED LIMIT 1) "
    f"RETURNING {TASK}"
)
_RUNNING = "SELECT count(*) FROM nexoro.tasks WHERE tenant_id = %s AND status = 'running'"
_OVER_LIMIT = (  # a downgrade left more active agents than the plan allows: the oldest keep working, the rest stop
    "WITH allowed AS (SELECT a.id FROM nexoro.agents AS a WHERE a.tenant_id = %s AND a.lifecycle = 'active' "
    "ORDER BY a.created_at, a.id LIMIT %s), "
    "ended AS (UPDATE nexoro.tasks SET status = 'failed', "
    f"error_code = '{AGENT_LIMIT}', error_message = 'the plan allows fewer active agents', "
    "completed_at = pg_catalog.now(), claimed_by = NULL, claim_expires_at = NULL, available_at = NULL, "
    "updated_at = pg_catalog.now() WHERE tenant_id = %s AND status IN ('queued', 'retrying') "
    "AND agent_id IS NOT NULL AND agent_id NOT IN (SELECT id FROM allowed) RETURNING id, agent_id, attempts), "
    "closed AS (UPDATE nexoro.task_steps SET status = 'cancelled', completed_at = pg_catalog.now() "
    "WHERE tenant_id = %s AND status IN ('pending', 'running') AND task_id IN (SELECT id FROM ended) RETURNING 1) "
    "INSERT INTO nexoro.task_events (tenant_id, task_id, type, agent_id, actor_id, data) "
    "SELECT %s, e.id, 'task.failed', e.agent_id, %s, "
    f"pg_catalog.jsonb_build_object('attempt', e.attempts::text, 'error_code', '{AGENT_LIMIT}') FROM ended AS e"
)
_STOP_HIT = "nexoro_admin.lease_stopped(claim_expires_at)"  # the lease ran out DURING a stop
_RETRY_LEFT = f"(attempts < max_attempts AND NOT {_STOP_HIT})"
_EXPIRE = (  # while all execution is stopped a lapsed lease ends for good, with its own code
    "UPDATE nexoro.tasks SET "
    f"status = CASE WHEN {_RETRY_LEFT} THEN 'retrying' ELSE 'failed' END, "
    f"available_at = CASE WHEN {_RETRY_LEFT} THEN pg_catalog.now() END, "
    f"completed_at = CASE WHEN {_RETRY_LEFT} THEN NULL ELSE pg_catalog.now() END, "
    f"error_code = CASE WHEN {_STOP_HIT} THEN 'execution_stopped' ELSE %s END, "
    f"error_message = CASE WHEN {_STOP_HIT} "
    "THEN 'all execution was stopped by Nexoro staff' ELSE 'the worker stopped responding' END, "
    "claimed_by = NULL, claim_expires_at = NULL, updated_at = pg_catalog.now() "
    "WHERE tenant_id = %s AND status = 'running' AND claim_expires_at < pg_catalog.now() "
    f"RETURNING {TASK}"
)
_END = (
    "claimed_by = NULL, claim_expires_at = NULL, updated_at = pg_catalog.now() "
    "WHERE tenant_id = %s AND id = %s AND status = 'running' AND attempts = %s AND claimed_by = %s "
    f"RETURNING {TASK}"
)
_RENEW = (  # the same fence as _END, and an expired claim is never revived
    "UPDATE nexoro.tasks SET "
    "claim_expires_at = pg_catalog.now() + pg_catalog.make_interval(secs => %s), "
    "updated_at = pg_catalog.now() "
    "WHERE tenant_id = %s AND id = %s AND status = 'running' AND attempts = %s AND claimed_by = %s "
    "AND claim_expires_at > pg_catalog.now() AND NOT nexoro_auth.tenant_suspended() "
    "AND NOT nexoro_admin.execution_stopped() "
    "AND (agent_id IS NULL OR agent_id NOT IN "
    "(SELECT a.id FROM nexoro.agents AS a WHERE a.staff_stopped)) "
    "RETURNING id"
)
_FINISH = {
    TaskStatus.COMPLETED: (
        "UPDATE nexoro.tasks SET status = 'completed', output = %s, error_code = NULL, "
        "error_message = NULL, completed_at = pg_catalog.now(), " + _END
    ),
    TaskStatus.FAILED: (
        "UPDATE nexoro.tasks SET status = 'failed', error_code = %s, error_message = %s, "
        "completed_at = pg_catalog.now(), " + _END
    ),
    TaskStatus.RETRYING: (
        "UPDATE nexoro.tasks SET status = 'retrying', error_code = %s, error_message = %s, "
        "available_at = pg_catalog.now() + pg_catalog.make_interval(secs => %s), " + _END
    ),
}
_CANCEL = (
    "WITH RECURSIVE tree AS (SELECT id FROM nexoro.tasks WHERE tenant_id = %s AND id = %s "
    "UNION ALL SELECT t.id FROM nexoro.tasks AS t JOIN tree ON t.parent_task_id = tree.id "
    "WHERE t.tenant_id = %s) "
    "UPDATE nexoro.tasks SET status = 'cancelled', completed_at = pg_catalog.now(), "
    "claimed_by = NULL, claim_expires_at = NULL, updated_at = pg_catalog.now() "
    "WHERE tenant_id = %s AND id IN (SELECT id FROM tree) "
    f"AND status NOT IN ('completed', 'failed', 'cancelled') RETURNING {TASK}"
)
_STEPS_RESUME = (
    "UPDATE nexoro.task_steps SET status = 'pending', started_at = NULL, completed_at = NULL, "
    "error_code = NULL, error_message = NULL "
    "WHERE tenant_id = %s AND task_id = %s AND status IN ('running', 'failed')"
)
_STEPS_CLOSE = (
    "UPDATE nexoro.task_steps SET status = 'cancelled', completed_at = pg_catalog.now() "
    "WHERE tenant_id = %s AND task_id = %s AND status IN ('pending', 'running')"
)
_MOVE_STEP = (
    "UPDATE nexoro.task_steps AS s SET status = %s, output = %s, error_code = %s, "
    "error_message = %s, "
    "started_at = CASE WHEN %s = 'running' THEN pg_catalog.now() ELSE s.started_at END, "
    "completed_at = CASE WHEN %s = 'running' THEN NULL ELSE pg_catalog.now() END "
    "WHERE s.tenant_id = %s AND s.task_id = %s AND s.id = %s AND s.status = %s "
    "AND EXISTS (SELECT 1 FROM nexoro.tasks AS t WHERE t.tenant_id = s.tenant_id "
    "AND t.id = s.task_id AND t.status = 'running' AND t.attempts = %s AND t.claimed_by = %s) "
    f"RETURNING {', '.join('s.' + c for c in _STEP_COLUMNS)}"
)
_STEP_EVENT = {
    StepStatus.RUNNING: EventType.STEP_STARTED,
    StepStatus.COMPLETED: EventType.STEP_COMPLETED,
    StepStatus.FAILED: EventType.STEP_FAILED,
}

_OPEN = "('pending', 'approved', 'rejected')"
_INSERT_APPROVAL = (
    "INSERT INTO nexoro.approvals (id, tenant_id, task_id, step_id, agent_id, tool_id, "
    "tool_version, connection_id, payload, payload_digest, requested_by, expires_at) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
    "pg_catalog.now() + pg_catalog.make_interval(secs => %s)) "
    f"ON CONFLICT (tenant_id, task_id, payload_digest) WHERE status IN {_OPEN} DO NOTHING "
    f"RETURNING {APPROVAL}"
)
_FIND_OPEN_APPROVAL = (
    f"SELECT {APPROVAL} FROM nexoro.approvals WHERE tenant_id = %s AND task_id = %s "
    f"AND payload_digest = %s AND status IN {_OPEN}"
)
_GET_APPROVAL = f"SELECT {APPROVAL} FROM nexoro.approvals WHERE tenant_id = %s AND id = %s"
_LOCK_APPROVAL = (
    f"SELECT {APPROVAL}, expires_at <= pg_catalog.now() FROM nexoro.approvals "
    "WHERE tenant_id = %s AND id = %s FOR UPDATE"
)
_EXPIRE_APPROVALS = (
    "UPDATE nexoro.approvals SET status = 'expired' WHERE tenant_id = %s "
    "AND status IN ('pending', 'approved') AND expires_at <= pg_catalog.now() "
    f"RETURNING {APPROVAL}"
)
_CONSUME_APPROVAL = (
    "UPDATE nexoro.approvals SET status = 'consumed', consumed_at = pg_catalog.now() "
    "WHERE tenant_id = %s AND task_id = %s AND payload_digest = %s AND status = 'approved' "
    f"AND expires_at > pg_catalog.now() RETURNING {APPROVAL}"
)
_DECIDE_APPROVAL = (
    "UPDATE nexoro.approvals SET status = %s, decided_by = %s, decided_at = pg_catalog.now(), "
    "decision_reason = %s WHERE tenant_id = %s AND id = %s AND status = 'pending' "
    f"AND expires_at > pg_catalog.now() RETURNING {APPROVAL}"
)
_REVOKE_APPROVAL = (
    "UPDATE nexoro.approvals SET status = 'revoked' WHERE tenant_id = %s AND id = %s "
    f"AND status = 'approved' RETURNING {APPROVAL}"
)
_REVOKE_OPEN = (
    "UPDATE nexoro.approvals SET status = 'revoked' WHERE tenant_id = %s AND task_id = %s "
    f"AND status IN ('pending', 'approved') RETURNING {APPROVAL}"
)
_LOCK_TASK_ATTEMPTS = (
    "SELECT status, attempts, max_attempts FROM nexoro.tasks WHERE tenant_id = %s AND id = %s "
    "FOR UPDATE"
)
_REQUEUE_AFTER_APPROVAL = (
    "UPDATE nexoro.tasks SET status = 'queued', max_attempts = %s, updated_at = pg_catalog.now() "
    "WHERE tenant_id = %s AND id = %s AND status = 'awaiting_approval' "
    f"RETURNING {TASK}"
)
_FAIL_WAITING = (
    "UPDATE nexoro.tasks SET status = 'failed', error_code = %s, "
    "error_message = 'the approval did not come', completed_at = pg_catalog.now(), "
    "updated_at = pg_catalog.now() WHERE tenant_id = %s AND id = %s "
    f"AND status = 'awaiting_approval' RETURNING {TASK}"
)
_PAUSE = (
    "UPDATE nexoro.tasks SET status = 'awaiting_approval', claimed_by = NULL, "
    "claim_expires_at = NULL, updated_at = pg_catalog.now() WHERE tenant_id = %s AND id = %s "
    f"AND status = 'running' AND attempts = %s AND claimed_by = %s RETURNING {TASK}"
)
_PAUSE_BY_PERSON = (
    "UPDATE nexoro.tasks SET status = 'paused', claimed_by = NULL, claim_expires_at = NULL, "
    "available_at = pg_catalog.now() + pg_catalog.make_interval(secs => %s), "
    "updated_at = pg_catalog.now() WHERE tenant_id = %s AND id = %s "
    f"AND status = 'running' AND attempts = %s AND claimed_by = %s RETURNING {TASK}"
)
_LOCK_PAUSED = (  # one person at a time: who holds it is read and changed under this lock
    f"SELECT {TASK} FROM nexoro.tasks WHERE tenant_id = %s AND id = %s AND status = 'paused' "
    "AND available_at > pg_catalog.now() FOR UPDATE"
)
_CONTROLLER = (
    "SELECT type, actor_id FROM nexoro.task_events WHERE tenant_id = %s AND task_id = %s "
    f"AND type IN {CONTROL_EVENTS} ORDER BY seq DESC LIMIT 1"
)
_LAST_STARTS = (
    "SELECT type FROM nexoro.task_events WHERE tenant_id = %s AND task_id = %s "
    "AND type IN ('task.started', 'task.resumed') ORDER BY seq DESC LIMIT 2"
)
_RESUME_PAUSED = (
    "UPDATE nexoro.tasks SET status = 'queued', max_attempts = %s, available_at = NULL, "
    "updated_at = pg_catalog.now() WHERE tenant_id = %s AND id = %s AND status = 'paused' "
    f"RETURNING {TASK}"
)
_EXPIRE_PAUSED = (
    f"UPDATE nexoro.tasks SET status = 'failed', error_code = '{PAUSE_EXPIRED}', "
    f"error_message = '{WAITED_IN_VAIN[1]}', completed_at = pg_catalog.now(), "
    "available_at = NULL, updated_at = pg_catalog.now() "
    "WHERE tenant_id = %s AND status = 'paused' AND available_at <= pg_catalog.now() "
    f"RETURNING {TASK}"
)
_STEPS_UNSTART = (
    "UPDATE nexoro.task_steps SET status = 'pending', started_at = NULL "
    "WHERE tenant_id = %s AND task_id = %s AND status = 'running'"
)
_APPROVAL_EVENT = {
    "approved": EventType.APPROVAL_APPROVED,
    "rejected": EventType.APPROVAL_REJECTED,
    "consumed": EventType.APPROVAL_CONSUMED,
    "expired": EventType.APPROVAL_EXPIRED,
    "revoked": EventType.APPROVAL_REVOKED,
    "pending": EventType.APPROVAL_REQUESTED,
}

_UNIQUE_VIOLATION = "23505"
_FOREIGN_KEY_VIOLATION = "23503"
_KNOWN = {
    _UNIQUE_VIOLATION: ConflictError,  # the idempotency key is already used
    _FOREIGN_KEY_VIOLATION: TenantNotFoundError,  # no such agent, skill, conversation or parent
    "23514": ConflictError,  # a state rule refused it (a decider equal to the requester...)
}


def _task(row: Row, tenant: UUID) -> Task:
    return _build(Task, _TASK_COLUMNS, row, tenant)


def _step(row: Row, tenant: UUID) -> Step:
    return _build(Step, _STEP_COLUMNS, row, tenant)


def _event(
    connection: Connection,
    principal: TenantPrincipal,
    task_id: UUID,
    kind: EventType,
    agent_id: UUID | None,
    **data: object,
) -> None:
    connection.exec_driver_sql(
        _INSERT_EVENT,
        (
            principal.tenant.tenant_id,
            task_id,
            kind.value,
            agent_id,
            principal.user_id,
            Jsonb(event_data(**data)),
        ),
    )


def _approval(row: Row, tenant: UUID) -> Approval:
    return _build(Approval, _APPROVAL_COLUMNS, row[: len(_APPROVAL_COLUMNS)], tenant)


def _approval_event(
    connection: Connection,
    principal: TenantPrincipal,
    approval: Approval,
    kind: EventType,
    edited_by: UUID | None = None,
) -> None:
    _event(
        connection,
        principal,
        approval.task_id,
        kind,
        approval.agent_id,
        approval_id=approval.id,
        tool_id=approval.tool_id,
        payload_digest=approval.payload_digest,
        edited_by=edited_by,
    )


def _fail_waiting(
    connection: Connection, principal: TenantPrincipal, task_id: UUID, code: str
) -> Task | None:
    tenant = principal.tenant.tenant_id
    row = _one(_rows(connection, _FAIL_WAITING, (code, tenant, task_id)))
    if row is None:
        return None
    task = _task(row, tenant)
    _settle_steps(connection, tenant, task_id, TaskStatus.FAILED)
    _event(connection, principal, task_id, EventType.FAILED, task.agent_id, error_code=code)
    return task


def _settle_steps(connection: Connection, tenant: UUID, task_id: UUID, new: TaskStatus) -> None:
    """Retry resumes where it stopped (completed steps stay); an ended task closes open ones."""
    if new is TaskStatus.RETRYING:
        connection.exec_driver_sql(_STEPS_RESUME, (tenant, task_id))
    elif new in (TaskStatus.FAILED, TaskStatus.CANCELLED):
        connection.exec_driver_sql(_STEPS_CLOSE, (tenant, task_id))


# What a customer asked for, not the work it spawned: mirrors ``isCustomerTask`` on the client.
_CUSTOMER_ONLY = (
    "parent_task_id IS NULL AND origin <> 'delegation' "
    "AND coalesce(idempotency_key, '') !~ '^(reply|synth|delegate|escalate):'"
)


# A chat request is saved with a shortened title and no description: its words are the prompt of its
# first step. Only chat turns, so an internal prompt is never searched.
_SEARCH = (
    "(strpos(lower(title || chr(10) || description), lower(%s)) > 0 OR "
    "(idempotency_key LIKE 'turn:%%' AND EXISTS (SELECT 1 FROM nexoro.task_steps AS s "
    "WHERE s.tenant_id = tasks.tenant_id AND s.task_id = tasks.id "
    "AND strpos(lower(s.input #>> '{model,prompt}'), lower(%s)) > 0)))"
)


class PostgresTaskRepository:
    def __init__(self, engine: Engine, signer: TenantContextSigner) -> None:
        self._engine = engine
        self._signer = signer

    def _run(self, principal: TenantPrincipal, work: Any) -> Any:
        return run_in_tenant_transaction(self._engine, self._signer, principal, work, _KNOWN)

    # ------------------------------------------------------------------ writes

    def insert_task(
        self, principal: TenantPrincipal, task: NewTask, steps: Sequence[NewStep]
    ) -> Task:
        tenant = principal.tenant.tenant_id
        params = (
            task.id,
            tenant,
            task.title,
            task.description,
            Jsonb(task.input),
            task.status.value,
            task.priority,
            task.agent_id,
            task.agent_version,
            task.skill_id,
            task.skill_version,
            task.subject_ref,
            task.conversation_id,
            task.parent_task_id,
            task.delegated_by_agent_id,
            task.depth,
            task.origin.value,
            task.max_attempts,
            task.tool_scope,
            task.idempotency_key,
            task.request_hash,
            principal.user_id,
        )

        def work(c: Connection) -> Task:
            stored = _one(_rows(c, _INSERT_TASK, params))
            if stored is None:
                raise _corrupt()
            for s in steps:
                c.exec_driver_sql(
                    _INSERT_STEP,
                    (s.id, tenant, task.id, s.step_order, s.title, s.agent_id, Jsonb(s.input)),
                )
            _event(
                c, principal, task.id, EventType.CREATED, task.agent_id, origin=task.origin.value
            )
            if task.agent_id is not None:
                _event(c, principal, task.id, EventType.ASSIGNED, task.agent_id)
                _event(c, principal, task.id, EventType.QUEUED, task.agent_id)
            if task.parent_task_id is not None:
                _event(
                    c,
                    principal,
                    task.parent_task_id,
                    EventType.DELEGATED,
                    task.delegated_by_agent_id,
                    child_task_id=task.id,
                    to_agent_id=task.agent_id,
                )
            return _task(stored, tenant)

        result: Task = self._run(principal, work)
        return result

    def assign(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        agent_id: UUID,
        agent_version: int | None = None,
    ) -> Task | None:
        tenant = principal.tenant.tenant_id

        def work(c: Connection) -> Task | None:
            prior = _one(_rows(c, _LOCK_TASK, (tenant, task_id)))
            if prior is None:
                return None
            row = _one(_rows(c, _ASSIGN, (agent_id, agent_version, tenant, task_id)))
            if row is None:
                return None
            _event(c, principal, task_id, EventType.ASSIGNED, agent_id, previous_agent_id=prior[1])
            if prior[0] == TaskStatus.PENDING.value:
                _event(c, principal, task_id, EventType.QUEUED, agent_id)
            return _task(row, tenant)

        result: Task | None = self._run(principal, work)
        return result

    def claim_next(
        self, principal: TenantPrincipal, worker: str, lease_seconds: int
    ) -> Task | None:
        tenant = principal.tenant.tenant_id

        def work(c: Connection) -> Task | None:
            if c.exec_driver_sql("SELECT nexoro_auth.tenant_suspended()").scalar_one() or (
                c.exec_driver_sql("SELECT nexoro_admin.execution_stopped()").scalar_one()
            ):
                return None  # a stopped tenant, or all execution, is refused cleanly
            plan = current(c, tenant)  # the plan is read on every claim: a change applies at once
            if plan.max_agents is not None:
                c.exec_driver_sql(
                    _OVER_LIMIT,
                    (tenant, plan.max_agents, tenant, tenant, tenant, principal.user_id),
                )
            if plan.max_concurrent_tasks is not None:
                serialise(c, f"claims:{tenant}")  # two workers cannot both take the last place
                if c.exec_driver_sql(_RUNNING, (tenant,)).scalar_one() >= plan.max_concurrent_tasks:
                    return None  # the task waits in the queue
            # no desktops in the plan (0): claimed all the same, so it fails with that reason
            room = min(plan.max_desktops or MAX_PER_CLIENT, MAX_PER_CLIENT)
            row = _one(_rows(c, _CLAIM, (worker, float(lease_seconds), tenant, tenant, room)))
            if row is None:
                return None
            task = _task(row, tenant)
            _event(c, principal, task.id, EventType.STARTED, task.agent_id, attempt=task.attempts)
            return task

        result: Task | None = self._run(principal, work)
        return result

    def tenant_suspended(self, principal: TenantPrincipal) -> bool:
        stopped: bool = self._run(
            principal,
            lambda c: bool(c.exec_driver_sql("SELECT nexoro_auth.tenant_suspended()").scalar_one()),
        )
        return stopped

    def execution_stopped(self, principal: TenantPrincipal) -> bool:
        halted: bool = self._run(
            principal,
            lambda c: bool(
                c.exec_driver_sql("SELECT nexoro_admin.execution_stopped()").scalar_one()
            ),
        )
        return halted

    def agent_stopped(self, principal: TenantPrincipal, agent_id: UUID) -> bool:
        tenant = principal.tenant.tenant_id
        stopped: bool = self._run(
            principal,
            lambda c: bool(
                c.exec_driver_sql(
                    "SELECT COALESCE(pg_catalog.bool_or(staff_stopped), false) FROM nexoro.agents "
                    "WHERE tenant_id = %s AND id = %s",
                    (tenant, agent_id),
                ).scalar_one()
            ),
        )
        return stopped

    def renew_lease(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        *,
        attempt: int,
        worker: str,
        lease_seconds: int,
    ) -> bool:
        params = (float(lease_seconds), principal.tenant.tenant_id, task_id, attempt, worker)

        def work(c: Connection) -> bool:
            if c.exec_driver_sql("SELECT nexoro_auth.tenant_suspended()").scalar_one() or (
                c.exec_driver_sql("SELECT nexoro_admin.execution_stopped()").scalar_one()
            ):
                return False  # no lease is extended while the tenant or all execution is stopped
            return _one(_rows(c, _RENEW, params)) is not None

        renewed: bool = self._run(principal, work)
        return renewed

    def expire_leases(self, principal: TenantPrincipal) -> list[Task]:
        tenant = principal.tenant.tenant_id

        def work(c: Connection) -> list[Task]:
            tasks = [_task(r, tenant) for r in _rows(c, _EXPIRE, (LEASE_EXPIRED, tenant))]
            for task in tasks:
                _settle_steps(c, tenant, task.id, task.status)
                kind = (
                    EventType.RETRYING if task.status is TaskStatus.RETRYING else EventType.FAILED
                )
                _event(c, principal, task.id, kind, task.agent_id, error_code=task.error_code)
            return tasks

        result: list[Task] = self._run(principal, work)
        return result

    def finish(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        *,
        attempt: int,
        worker: str,
        new: TaskStatus,
        output: dict[str, Any] | None,
        error_code: str | None,
        error_message: str | None,
        retry_in: int | None,
    ) -> Task | None:
        tenant = principal.tenant.tenant_id
        if new is TaskStatus.COMPLETED:
            values: tuple[Any, ...] = (Jsonb(output if output is not None else {}),)
        elif new is TaskStatus.FAILED:
            values = (error_code, error_message)
        else:
            values = (error_code, error_message, float(retry_in or 0))
        params = (*values, tenant, task_id, attempt, worker)
        kind = {
            TaskStatus.COMPLETED: EventType.COMPLETED,
            TaskStatus.FAILED: EventType.FAILED,
            TaskStatus.RETRYING: EventType.RETRYING,
        }[new]

        def work(c: Connection) -> Task | None:
            row = _one(_rows(c, _FINISH[new], params))
            if row is None:
                return None
            task = _task(row, tenant)
            _settle_steps(c, tenant, task_id, new)
            _event(
                c, principal, task_id, kind, task.agent_id, attempt=attempt, error_code=error_code
            )
            return task

        result: Task | None = self._run(principal, work)
        return result

    def cancel_tree(
        self, principal: TenantPrincipal, task_id: UUID, reason: str | None
    ) -> list[Task]:
        tenant = principal.tenant.tenant_id

        def work(c: Connection) -> list[Task]:
            tasks = [_task(r, tenant) for r in _rows(c, _CANCEL, (tenant, task_id, tenant, tenant))]
            for task in tasks:
                _settle_steps(c, tenant, task.id, TaskStatus.CANCELLED)
                _event(c, principal, task.id, EventType.CANCELLED, task.agent_id, reason=reason)
                for open_row in _rows(c, _REVOKE_OPEN, (tenant, task.id)):
                    _approval_event(
                        c, principal, _approval(open_row, tenant), EventType.APPROVAL_REVOKED
                    )
            return tasks

        result: list[Task] = self._run(principal, work)
        return result

    def move_step(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        step_id: UUID,
        *,
        attempt: int,
        worker: str,
        expected: StepStatus,
        new: StepStatus,
        output: dict[str, Any] | None,
        error_code: str | None,
        error_message: str | None,
    ) -> Step | None:
        tenant = principal.tenant.tenant_id
        params = (
            new.value,
            Jsonb(output) if output is not None else None,
            error_code,
            error_message,
            new.value,
            new.value,
            tenant,
            task_id,
            step_id,
            expected.value,
            attempt,
            worker,
        )

        def work(c: Connection) -> Step | None:
            row = _one(_rows(c, _MOVE_STEP, params))
            if row is None:
                return None
            step = _step(row, tenant)
            _event(
                c,
                principal,
                task_id,
                _STEP_EVENT[new],
                step.agent_id,
                step_id=step_id,
                step_order=step.step_order,
                error_code=error_code,
            )
            return step

        result: Step | None = self._run(principal, work)
        return result

    # ------------------------------------------------------------------ approvals

    def request_approval(
        self, principal: TenantPrincipal, task_id: UUID, new: NewApproval
    ) -> tuple[Approval, bool] | None:
        tenant = principal.tenant.tenant_id
        params = (
            uuid4(), tenant, task_id, new.step_id, new.agent_id, new.tool_id, new.tool_version,
            new.connection_id, Jsonb(new.payload), new.payload_digest, principal.user_id,
            float(new.ttl_seconds),
        )  # fmt: skip

        def work(c: Connection) -> tuple[Approval, bool] | None:
            self._expire(c, principal)
            task = _one(_rows(c, _GET_TASK, (tenant, task_id)))
            if task is None or _task(task, tenant).status in (
                TaskStatus.COMPLETED,
                TaskStatus.FAILED,
                TaskStatus.CANCELLED,
            ):
                return None
            created = _one(_rows(c, _INSERT_APPROVAL, params))
            if created is not None:
                approval = _approval(created, tenant)
                _approval_event(c, principal, approval, EventType.APPROVAL_REQUESTED, new.edited_by)
                return approval, True
            existing = _one(_rows(c, _FIND_OPEN_APPROVAL, (tenant, task_id, new.payload_digest)))
            if existing is None:
                raise _corrupt()
            return _approval(existing, tenant), False

        result: tuple[Approval, bool] | None = self._run(principal, work)
        return result

    @staticmethod
    def _expire(c: Connection, principal: TenantPrincipal) -> list[Task]:
        tenant = principal.tenant.tenant_id
        failed: list[Task] = []
        for row in _rows(c, _EXPIRE_APPROVALS, (tenant,)):
            approval = _approval(row, tenant)
            _approval_event(c, principal, approval, EventType.APPROVAL_EXPIRED)
            task = _fail_waiting(c, principal, approval.task_id, "approval_expired")
            if task is not None:
                failed.append(task)
        for row in _rows(c, _EXPIRE_PAUSED, (tenant,)):
            task = _task(row, tenant)
            _settle_steps(c, tenant, task.id, TaskStatus.FAILED)
            _event(c, principal, task.id, EventType.FAILED, task.agent_id, error_code=PAUSE_EXPIRED)
            failed.append(task)
        return failed

    def expire_approvals(self, principal: TenantPrincipal) -> list[Task]:
        failed: list[Task] = self._run(principal, lambda c: self._expire(c, principal))
        return failed

    def consume_approval(
        self, principal: TenantPrincipal, task_id: UUID, payload_digest: str
    ) -> Approval | None:
        tenant = principal.tenant.tenant_id

        def work(c: Connection) -> Approval | None:
            row = _one(_rows(c, _CONSUME_APPROVAL, (tenant, task_id, payload_digest)))
            if row is None:
                return None
            approval = _approval(row, tenant)
            _approval_event(c, principal, approval, EventType.APPROVAL_CONSUMED)
            return approval

        result: Approval | None = self._run(principal, work)
        return result

    def get_approval(self, principal: TenantPrincipal, approval_id: UUID) -> Approval | None:
        tenant = principal.tenant.tenant_id
        rows: list[Row] = self._run(
            principal, lambda c: _rows(c, _GET_APPROVAL, (tenant, approval_id))
        )
        found = _one(rows)
        return _approval(found, tenant) if found else None

    def list_approvals(
        self,
        principal: TenantPrincipal,
        *,
        status: ApprovalStatus | None,
        task_id: UUID | None,
        limit: int,
    ) -> list[Approval]:
        tenant = principal.tenant.tenant_id
        where: list[str] = ["tenant_id = %s"]
        params: list[Any] = [tenant]
        for column, value in (("status", status.value if status else None), ("task_id", task_id)):
            if value is not None:
                where.append(f"{column} = %s")
                params.append(value)
        sql = (
            f"SELECT {APPROVAL} FROM nexoro.approvals WHERE {' AND '.join(where)} "
            "ORDER BY created_at DESC, id DESC LIMIT %s"
        )
        args = (*params, limit)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, args))
        return [_approval(r, tenant) for r in rows]

    def decide_approval(
        self, principal: TenantPrincipal, approval_id: UUID, *, approve: bool, reason: str | None
    ) -> Approval | None:
        tenant = principal.tenant.tenant_id
        status = ApprovalStatus.APPROVED if approve else ApprovalStatus.REJECTED
        params = (status.value, principal.user_id, reason, tenant, approval_id)

        def work(c: Connection) -> Approval | None:
            row = _one(_rows(c, _DECIDE_APPROVAL, params))
            if row is None:
                return None
            approval = _approval(row, tenant)
            _approval_event(c, principal, approval, _APPROVAL_EVENT[status.value])
            task = _one(_rows(c, _LOCK_TASK_ATTEMPTS, (tenant, approval.task_id)))
            if task is None or task[0] != TaskStatus.AWAITING_APPROVAL.value:
                return approval
            if not approve:
                _fail_waiting(c, principal, approval.task_id, "approval_rejected")
                return approval
            new_max = min(int(task[2]) + 1, MAX_ATTEMPTS_CAP)  # a pause is not a failed attempt
            if int(task[1]) >= new_max:
                _fail_waiting(c, principal, approval.task_id, "attempts_exhausted")
            else:
                queued = _one(
                    _rows(c, _REQUEUE_AFTER_APPROVAL, (new_max, tenant, approval.task_id))
                )
                if queued is not None:
                    _event(c, principal, approval.task_id, EventType.QUEUED, approval.agent_id)
            return approval

        result: Approval | None = self._run(principal, work)
        return result

    def revoke_approval(self, principal: TenantPrincipal, approval_id: UUID) -> Approval | None:
        tenant = principal.tenant.tenant_id

        def work(c: Connection) -> Approval | None:
            row = _one(_rows(c, _REVOKE_APPROVAL, (tenant, approval_id)))
            if row is None:
                return None
            approval = _approval(row, tenant)
            _approval_event(c, principal, approval, EventType.APPROVAL_REVOKED)
            return approval

        result: Approval | None = self._run(principal, work)
        return result

    def pause_for_approval(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        *,
        attempt: int,
        worker: str,
        approval_id: UUID,
    ) -> str | None:
        tenant = principal.tenant.tenant_id

        def work(c: Connection) -> str | None:
            self._expire(c, principal)
            row = _one(_rows(c, _LOCK_APPROVAL, (tenant, approval_id)))
            if row is None:
                return None
            approval = _approval(row, tenant)
            if approval.task_id != task_id:
                return None
            if approval.status is not ApprovalStatus.PENDING:
                return {
                    ApprovalStatus.APPROVED: "approved",
                    ApprovalStatus.REJECTED: "rejected",
                }.get(approval.status, "stale")
            paused = _one(_rows(c, _PAUSE, (tenant, task_id, attempt, worker)))
            if paused is None:
                return None  # the claim was lost: nothing is written
            c.exec_driver_sql(_STEPS_UNSTART, (tenant, task_id))  # the protected action has not run
            _event(
                c, principal, task_id, EventType.AWAITING_APPROVAL, approval.agent_id,
                approval_id=approval_id,
            )  # fmt: skip
            return "paused"

        result: str | None = self._run(principal, work)
        return result

    # ------------------------------------------------------------------ a person at the computer

    def pause_for_person(
        self,
        principal: TenantPrincipal,
        task_id: UUID,
        *,
        attempt: int,
        worker: str,
        by: UUID,
        seconds: int,
    ) -> bool:
        tenant = principal.tenant.tenant_id

        def work(c: Connection) -> bool:
            row = _one(
                _rows(c, _PAUSE_BY_PERSON, (float(seconds), tenant, task_id, attempt, worker))
            )
            if row is None:
                return False
            c.exec_driver_sql(_STEPS_UNSTART, (tenant, task_id))
            agent = _task(row, tenant).agent_id
            _event(c, principal, task_id, EventType.PAUSED, agent, requested_by=by)
            return True

        paused: bool = self._run(principal, work)
        return paused

    @staticmethod
    def _controller(c: Connection, tenant: UUID, task_id: UUID) -> UUID | None:
        row = _one(_rows(c, _CONTROLLER, (tenant, task_id)))
        return row[1] if row is not None and row[0] == EventType.CONTROL_TAKEN.value else None

    def controller(self, principal: TenantPrincipal, task_id: UUID) -> UUID | None:
        tenant = principal.tenant.tenant_id
        holder: UUID | None = self._run(principal, lambda c: self._controller(c, tenant, task_id))
        return holder

    def take_control(self, principal: TenantPrincipal, task_id: UUID) -> bool:
        tenant = principal.tenant.tenant_id

        def work(c: Connection) -> bool:
            row = _one(_rows(c, _LOCK_PAUSED, (tenant, task_id)))
            holder = self._controller(c, tenant, task_id)
            if row is None or holder not in (None, principal.user_id):
                return False
            if holder is None:
                agent = _task(row, tenant).agent_id
                _event(c, principal, task_id, EventType.CONTROL_TAKEN, agent)
            return True

        taken: bool = self._run(principal, work)
        return taken

    def record_control(self, principal: TenantPrincipal, task_id: UUID, **action: object) -> bool:
        tenant = principal.tenant.tenant_id

        def work(c: Connection) -> bool:
            row = _one(_rows(c, _LOCK_PAUSED, (tenant, task_id)))
            if row is None or self._controller(c, tenant, task_id) != principal.user_id:
                return False
            agent = _task(row, tenant).agent_id
            _event(c, principal, task_id, EventType.CONTROL_ACTION, agent, **action)
            return True

        recorded: bool = self._run(principal, work)
        return recorded

    def resume_paused(self, principal: TenantPrincipal, task_id: UUID) -> Task | None:
        tenant = principal.tenant.tenant_id

        def work(c: Connection) -> Task | None:
            row = _one(_rows(c, _LOCK_PAUSED, (tenant, task_id)))
            holder = self._controller(c, tenant, task_id)
            if row is None or holder not in (None, principal.user_id):
                return None
            task = _task(row, tenant)
            if holder is not None:
                _event(c, principal, task_id, EventType.CONTROL_RETURNED, task.agent_id)
            new_max = min(task.max_attempts + 1, MAX_ATTEMPTS_CAP)  # a pause is no failed attempt
            queued = _one(_rows(c, _RESUME_PAUSED, (new_max, tenant, task_id)))
            _event(c, principal, task_id, EventType.RESUMED, task.agent_id)
            return _task(queued, tenant) if queued else None

        result: Task | None = self._run(principal, work)
        return result

    def was_resumed(self, principal: TenantPrincipal, task_id: UUID) -> bool:
        args = (principal.tenant.tenant_id, task_id)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, _LAST_STARTS, args))
        return [r[0] for r in rows] == [EventType.STARTED.value, EventType.RESUMED.value]

    # ------------------------------------------------------------------ reads

    def get_task(self, principal: TenantPrincipal, task_id: UUID) -> Task | None:
        tenant = principal.tenant.tenant_id
        rows: list[Row] = self._run(principal, lambda c: _rows(c, _GET_TASK, (tenant, task_id)))
        found = _one(rows)
        return _task(found, tenant) if found else None

    def now(self, principal: TenantPrincipal) -> datetime:
        rows: list[Row] = self._run(principal, lambda c: _rows(c, "SELECT pg_catalog.now()", ()))
        found = _one(rows)
        assert found is not None  # noqa: S101 - SELECT now() always returns a row
        value: datetime = found[0]
        return value

    def find_by_key(self, principal: TenantPrincipal, key: str) -> Task | None:
        tenant = principal.tenant.tenant_id
        rows: list[Row] = self._run(principal, lambda c: _rows(c, _FIND_KEY, (tenant, key)))
        found = _one(rows)
        return _task(found, tenant) if found else None

    def list_tasks(
        self,
        principal: TenantPrincipal,
        *,
        status: TaskStatus | None,
        agent_id: UUID | None,
        parent_task_id: UUID | None,
        limit: int,
        statuses: Sequence[TaskStatus] = (),
        customer_only: bool = False,
        search: str = "",
        before: UUID | None = None,
    ) -> list[Task]:
        tenant = principal.tenant.tenant_id
        where: list[str] = ["tenant_id = %s"]
        params: list[Any] = [tenant]
        for column, value in (
            ("status", status.value if status else None),
            ("agent_id", agent_id),
            ("parent_task_id", parent_task_id),
        ):
            if value is not None:
                where.append(f"{column} = %s")
                params.append(value)
        if statuses:
            where.append("status = ANY(%s)")
            params.append([s.value for s in statuses])
        if customer_only:
            where.append(_CUSTOMER_ONLY)
        if search:
            where.append(_SEARCH)
            params += [search, search]
        if before is not None:  # an unknown or foreign id matches no row, so the page is empty
            where.append(
                "(created_at, id) < "
                "(SELECT created_at, id FROM nexoro.tasks WHERE tenant_id = %s AND id = %s)"
            )
            params += [tenant, before]
        sql = (
            f"SELECT {TASK} FROM nexoro.tasks WHERE {' AND '.join(where)} "
            "ORDER BY created_at DESC, id DESC LIMIT %s"
        )
        args = (*params, limit)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, args))
        return [_task(r, tenant) for r in rows]

    def list_steps(self, principal: TenantPrincipal, task_id: UUID) -> list[Step]:
        tenant = principal.tenant.tenant_id
        sql = (
            f"SELECT {STEP} FROM nexoro.task_steps WHERE tenant_id = %s AND task_id = %s "
            "ORDER BY step_order"
        )
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, (tenant, task_id)))
        return [_step(r, tenant) for r in rows]

    def list_events(
        self, principal: TenantPrincipal, task_id: UUID, *, after_seq: int, limit: int
    ) -> list[Event]:
        tenant = principal.tenant.tenant_id
        sql = (
            f"SELECT {EVENT} FROM nexoro.task_events WHERE tenant_id = %s AND task_id = %s "
            "AND seq > %s ORDER BY seq LIMIT %s"
        )
        args = (tenant, task_id, after_seq, limit)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, args))
        return [_build(Event, _EVENT_COLUMNS, r, tenant) for r in rows]
