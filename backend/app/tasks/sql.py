# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``tsk1_0001``: tasks, task steps and task events. Reviewed offline only.

Same isolation as agents, skills and memory (DECISIONS S1, S3b): forced RLS, policies for
``nexoro_app`` only comparing ``tenant_id`` with ``nexoro_sec.current_tenant_id()``, exact
column-level grants, the boundary asserted inside the migration, and composite ``(…_id, tenant_id)``
foreign keys so a row can only point at a row of its own tenant: the agent, the delegating agent,
the pinned skill version, the conversation and the parent task.

What the database itself guarantees, beyond the application:

- The task row is the durable queue entry. Workers claim with ``FOR UPDATE SKIP LOCKED`` (see
  ``app.tasks.postgres``); no Redis, Celery or extension is needed.
- A task's definition is immutable: ``title``, ``input``, ``priority``, the parent, the skill pin
  and the idempotency key have no UPDATE grant. Only state moves (status, agent, attempts, output,
  error, claim, timestamps). Timestamps are never client-supplied: they have defaults or are set by
  the database clock.
- Lifecycle shape is CHECKed: a queued, running or retrying task has an agent; a running task has a
  claim; a terminal status and ``completed_at`` go together; a child (``depth`` > 0) has a parent
  and a delegating agent and ``depth`` is at most 3; ``attempts`` never exceeds ``max_attempts``.
- ``parent_task_id`` cannot be changed after insert and a parent must already exist, so the
  delegation graph is a tree: a cycle cannot be stored.
- At most one task per (tenant, idempotency key): a duplicate request is a unique violation.
- Events are append-only (SELECT and INSERT only) and tasks are never deleted, so the execution
  history cannot be rewritten by the application role. ``task_events.seq`` is the order.
"""

from typing import Final

from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE, SCHEMA_APP, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.db.tenant_sql import CURRENT_TENANT, acl_check
from app.memory.sql import REVISION as PREVIOUS_REVISION
from app.skills.sql import (
    _boundary_check,
    _grants,
    _no_data,
    _policy,
    _protect,
)

REVISION: Final = "tsk1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

TASKS: Final = f"{SCHEMA_APP}.tasks"
STEPS: Final = f"{SCHEMA_APP}.task_steps"
EVENTS: Final = f"{SCHEMA_APP}.task_events"
_TENANTS: Final = f"{SCHEMA_APP}.tenants"
_AGENTS: Final = f"{SCHEMA_APP}.agents"
_VERSIONS: Final = f"{SCHEMA_APP}.skill_versions"
_CONVERSATIONS: Final = f"{SCHEMA_APP}.conversations"

_TASK_INSERT = (
    "id",
    "tenant_id",
    "title",
    "description",
    "input",
    "status",
    "priority",
    "agent_id",
    "skill_id",
    "skill_version",
    "subject_ref",
    "conversation_id",
    "parent_task_id",
    "delegated_by_agent_id",
    "depth",
    "origin",
    "max_attempts",
    "idempotency_key",
    "request_hash",
    "created_by",
)
_TASK_UPDATE = (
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
)
_STEP_INSERT = ("id", "tenant_id", "task_id", "step_order", "title", "agent_id", "input")
_STEP_UPDATE = (
    "status",
    "output",
    "error_code",
    "error_message",
    "started_at",
    "completed_at",
)
_EVENT_INSERT = ("tenant_id", "task_id", "type", "agent_id", "actor_id", "data")

_SUBJECT = "'^[A-Za-z0-9._:@-]{1,128}$'"
_TERMINAL = "('completed', 'failed', 'cancelled')"
_EVENT_TYPES = (
    "task.created",
    "task.assigned",
    "task.queued",
    "task.started",
    "task.completed",
    "task.failed",
    "task.retrying",
    "task.cancelled",
    "task.delegated",
    "step.started",
    "step.completed",
    "step.failed",
)

# (table, policy-name prefix, commands) in creation order
POLICIES: Final = {
    TASKS: ("tsk1_tasks", ("SELECT", "INSERT", "UPDATE")),
    STEPS: ("tsk1_steps", ("SELECT", "INSERT", "UPDATE")),
    EVENTS: ("tsk1_events", ("SELECT", "INSERT")),
}


def policy_name(table: str, command: str) -> str:
    return f"{POLICIES[table][0]}_{command.lower()}"


_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{CURRENT_TENANT}') IS NULL
     OR pg_catalog.to_regclass('{SCHEMA_APP}.memories') IS NULL
     OR pg_catalog.to_regclass('{SCHEMA_APP}.skill_versions') IS NULL THEN
    RAISE EXCEPTION 'tsk1 prerequisite: apply mem1_0001 first';
  END IF;
END
$do$"""


def _tenant_policies(table: str) -> list[Statement]:
    return [_policy(table, policy_name(table, c), c) for c in POLICIES[table][1]]


def upgrade_statements() -> list[Statement]:
    out: list[Statement] = [_s("check prerequisites", _PREREQUISITES)]
    out += _as(
        SEC_OWNER_ROLE,
        _s(
            "temporary: owner may reference the tenant (schema)",
            f"GRANT USAGE ON SCHEMA {SCHEMA_SEC} TO {OWNER_ROLE}",
        ),
        _s(
            "temporary: owner may reference the tenant (function)",
            f"GRANT EXECUTE ON FUNCTION {CURRENT_TENANT} TO {OWNER_ROLE}",
        ),
    )
    tables: list[Statement] = [
        _s(
            "tasks",
            f"CREATE TABLE {TASKS} (\n"
            "  id uuid PRIMARY KEY,\n"
            f"  tenant_id uuid NOT NULL REFERENCES {_TENANTS} (id),\n"
            "  title text NOT NULL CONSTRAINT tasks_title_check "
            "CHECK (pg_catalog.char_length(title) BETWEEN 1 AND 200),\n"
            "  description text NOT NULL DEFAULT '' CONSTRAINT tasks_description_check "
            "CHECK (pg_catalog.char_length(description) <= 2000),\n"
            "  input jsonb NOT NULL DEFAULT '{}' CONSTRAINT tasks_input_check "
            "CHECK (pg_catalog.jsonb_typeof(input) = 'object' "
            "AND pg_catalog.octet_length(CAST(input AS text)) <= 20000),\n"
            "  output jsonb CONSTRAINT tasks_output_check "
            "CHECK (output IS NULL OR (pg_catalog.jsonb_typeof(output) = 'object' "
            "AND pg_catalog.octet_length(CAST(output AS text)) <= 20000)),\n"
            "  status text NOT NULL DEFAULT 'pending' CONSTRAINT tasks_status_check "
            "CHECK (status IN ('pending', 'queued', 'running', 'retrying', 'completed', 'failed', 'cancelled')),\n"
            "  priority smallint NOT NULL DEFAULT 50 CONSTRAINT tasks_priority_check "
            "CHECK (priority BETWEEN 0 AND 100),\n"
            "  agent_id uuid,\n"
            "  skill_id uuid,\n"
            "  skill_version integer,\n"
            "  subject_ref text CONSTRAINT tasks_subject_check "
            f"CHECK (subject_ref IS NULL OR subject_ref ~ {_SUBJECT}),\n"
            "  conversation_id uuid,\n"
            "  parent_task_id uuid,\n"
            "  delegated_by_agent_id uuid,\n"
            "  depth smallint NOT NULL DEFAULT 0 CONSTRAINT tasks_depth_check CHECK (depth BETWEEN 0 AND 3),\n"
            "  origin text NOT NULL DEFAULT 'api' CONSTRAINT tasks_origin_check "
            "CHECK (origin IN ('api', 'delegation', 'connector')),\n"
            "  attempts integer NOT NULL DEFAULT 0 CONSTRAINT tasks_attempts_check CHECK (attempts >= 0),\n"
            "  max_attempts integer NOT NULL DEFAULT 3 CONSTRAINT tasks_max_attempts_check "
            "CHECK (max_attempts BETWEEN 1 AND 10),\n"
            "  available_at timestamptz,\n"
            "  claimed_by text CONSTRAINT tasks_claimed_by_check "
            "CHECK (claimed_by IS NULL OR pg_catalog.char_length(claimed_by) BETWEEN 1 AND 128),\n"
            "  claim_expires_at timestamptz,\n"
            "  error_code text CONSTRAINT tasks_error_code_check "
            "CHECK (error_code IS NULL OR error_code ~ '^[a-z][a-z0-9_.-]{0,63}$'),\n"
            "  error_message text CONSTRAINT tasks_error_message_check "
            "CHECK (error_message IS NULL OR pg_catalog.char_length(error_message) <= 1000),\n"
            "  idempotency_key text CONSTRAINT tasks_key_check "
            "CHECK (idempotency_key IS NULL OR idempotency_key ~ '^[A-Za-z0-9._:-]{1,128}$'),\n"
            "  request_hash text CONSTRAINT tasks_hash_check "
            "CHECK (request_hash IS NULL OR request_hash ~ '^[0-9a-f]{64}$'),\n"
            "  created_by uuid NOT NULL,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  started_at timestamptz,\n"
            "  completed_at timestamptz,\n"
            "  CONSTRAINT tasks_attempts_limit CHECK (attempts <= max_attempts),\n"
            "  CONSTRAINT tasks_skill_pin_rule CHECK ((skill_id IS NULL) = (skill_version IS NULL)),\n"
            "  CONSTRAINT tasks_agent_rule CHECK (status NOT IN ('queued', 'running', 'retrying') OR agent_id IS NOT NULL),\n"
            "  CONSTRAINT tasks_claim_rule CHECK (status <> 'running' OR (claimed_by IS NOT NULL AND claim_expires_at IS NOT NULL)),\n"
            f"  CONSTRAINT tasks_terminal_rule CHECK ((status IN {_TERMINAL}) = (completed_at IS NOT NULL)),\n"
            "  CONSTRAINT tasks_delegation_rule CHECK ((parent_task_id IS NULL) = (depth = 0) "
            "AND (parent_task_id IS NULL) = (delegated_by_agent_id IS NULL) "
            "AND (origin = 'delegation') = (parent_task_id IS NOT NULL)),\n"
            "  CONSTRAINT tasks_id_tenant_key UNIQUE (id, tenant_id),\n"
            "  CONSTRAINT tasks_agent_fk FOREIGN KEY (agent_id, tenant_id) "
            f"REFERENCES {_AGENTS} (id, tenant_id),\n"
            "  CONSTRAINT tasks_delegator_fk FOREIGN KEY (delegated_by_agent_id, tenant_id) "
            f"REFERENCES {_AGENTS} (id, tenant_id),\n"
            "  CONSTRAINT tasks_skill_fk FOREIGN KEY (skill_id, skill_version, tenant_id) "
            f"REFERENCES {_VERSIONS} (skill_id, version, tenant_id),\n"
            "  CONSTRAINT tasks_conversation_fk FOREIGN KEY (conversation_id, tenant_id) "
            f"REFERENCES {_CONVERSATIONS} (id, tenant_id) ON DELETE SET NULL (conversation_id),\n"
            "  CONSTRAINT tasks_parent_fk FOREIGN KEY (parent_task_id, tenant_id) "
            f"REFERENCES {TASKS} (id, tenant_id)\n"
            ")",
        ),
        _s(
            "tasks: claim index",
            f"CREATE INDEX tasks_claim_idx ON {TASKS} (tenant_id, priority DESC, created_at, id) "
            "WHERE status IN ('queued', 'retrying')",
        ),
        _s(
            "tasks: lease index",
            f"CREATE INDEX tasks_lease_idx ON {TASKS} (tenant_id, claim_expires_at) WHERE status = 'running'",
        ),
        _s(
            "tasks: parent index",
            f"CREATE INDEX tasks_parent_idx ON {TASKS} (tenant_id, parent_task_id) WHERE parent_task_id IS NOT NULL",
        ),
        _s(
            "tasks: one task per idempotency key",
            f"CREATE UNIQUE INDEX tasks_idempotency_key ON {TASKS} (tenant_id, idempotency_key) "
            "WHERE idempotency_key IS NOT NULL",
        ),
        *_protect(TASKS),
        *_tenant_policies(TASKS),
        *_grants(TASKS, _TASK_INSERT, _TASK_UPDATE, delete=False),
        _s(
            "tasks: privileges as intended (asserted)",
            _boundary_check(TASKS, _TASK_INSERT, _TASK_UPDATE, delete=False, tag="tsk1"),
        ),
        _s(
            "task steps",
            f"CREATE TABLE {STEPS} (\n"
            "  id uuid PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  task_id uuid NOT NULL,\n"
            "  step_order integer NOT NULL CONSTRAINT task_steps_order_check CHECK (step_order BETWEEN 1 AND 20),\n"
            "  title text NOT NULL CONSTRAINT task_steps_title_check "
            "CHECK (pg_catalog.char_length(title) BETWEEN 1 AND 200),\n"
            "  agent_id uuid,\n"
            "  input jsonb NOT NULL DEFAULT '{}' CONSTRAINT task_steps_input_check "
            "CHECK (pg_catalog.jsonb_typeof(input) = 'object' "
            "AND pg_catalog.octet_length(CAST(input AS text)) <= 20000),\n"
            "  output jsonb CONSTRAINT task_steps_output_check "
            "CHECK (output IS NULL OR (pg_catalog.jsonb_typeof(output) = 'object' "
            "AND pg_catalog.octet_length(CAST(output AS text)) <= 20000)),\n"
            "  status text NOT NULL DEFAULT 'pending' CONSTRAINT task_steps_status_check "
            "CHECK (status IN ('pending', 'running', 'completed', 'failed', 'cancelled')),\n"
            "  error_code text CONSTRAINT task_steps_error_code_check "
            "CHECK (error_code IS NULL OR error_code ~ '^[a-z][a-z0-9_.-]{0,63}$'),\n"
            "  error_message text CONSTRAINT task_steps_error_message_check "
            "CHECK (error_message IS NULL OR pg_catalog.char_length(error_message) <= 1000),\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  started_at timestamptz,\n"
            "  completed_at timestamptz,\n"
            "  CONSTRAINT task_steps_terminal_rule "
            "CHECK ((status IN ('completed', 'failed', 'cancelled')) = (completed_at IS NOT NULL)),\n"
            "  CONSTRAINT task_steps_order_key UNIQUE (task_id, step_order),\n"
            "  CONSTRAINT task_steps_task_fk FOREIGN KEY (task_id, tenant_id) "
            f"REFERENCES {TASKS} (id, tenant_id),\n"
            "  CONSTRAINT task_steps_agent_fk FOREIGN KEY (agent_id, tenant_id) "
            f"REFERENCES {_AGENTS} (id, tenant_id)\n"
            ")",
        ),
        *_protect(STEPS),
        *_tenant_policies(STEPS),
        *_grants(STEPS, _STEP_INSERT, _STEP_UPDATE, delete=False),
        _s(
            "task steps: privileges as intended (asserted)",
            _boundary_check(STEPS, _STEP_INSERT, _STEP_UPDATE, delete=False, tag="tsk1"),
        ),
        _s(
            "task events",
            f"CREATE TABLE {EVENTS} (\n"
            "  seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  task_id uuid NOT NULL,\n"
            "  type text NOT NULL CONSTRAINT task_events_type_check "
            f"CHECK (type IN ({', '.join(repr(t) for t in _EVENT_TYPES)})),\n"
            "  agent_id uuid,\n"
            "  actor_id uuid,\n"
            "  data jsonb NOT NULL DEFAULT '{}' CONSTRAINT task_events_data_check "
            "CHECK (pg_catalog.jsonb_typeof(data) = 'object' "
            "AND pg_catalog.octet_length(CAST(data AS text)) <= 4000),\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT task_events_task_fk FOREIGN KEY (task_id, tenant_id) "
            f"REFERENCES {TASKS} (id, tenant_id),\n"
            "  CONSTRAINT task_events_agent_fk FOREIGN KEY (agent_id, tenant_id) "
            f"REFERENCES {_AGENTS} (id, tenant_id)\n"
            ")",
        ),
        _s(
            "task events: history index",
            f"CREATE INDEX task_events_history_idx ON {EVENTS} (tenant_id, task_id, seq)",
        ),
        *_protect(EVENTS),
        *_tenant_policies(EVENTS),
        *_grants(EVENTS, _EVENT_INSERT, (), delete=False),
        _s(
            "task events: privileges as intended (asserted)",
            _boundary_check(EVENTS, _EVENT_INSERT, (), delete=False, tag="tsk1"),
        ),
    ]
    out += _as(OWNER_ROLE, *tables)
    out += _as(
        SEC_OWNER_ROLE,
        _s(
            "revoke the temporary schema grant",
            f"REVOKE USAGE ON SCHEMA {SCHEMA_SEC} FROM {OWNER_ROLE}",
        ),
        _s(
            "revoke the temporary function grant",
            f"REVOKE EXECUTE ON FUNCTION {CURRENT_TENANT} FROM {OWNER_ROLE}",
        ),
        _s(
            "current_tenant_id: owner and application only (asserted)",
            acl_check(CURRENT_TENANT, (APP_ROLE,), SEC_OWNER_ROLE),
        ),
    )
    return out


def downgrade_statements() -> list[Statement]:
    """Dependents first. Refuses while any of the three tables holds data."""
    return _as(
        OWNER_ROLE,
        *_no_data(EVENTS, STEPS, TASKS),
        _s("drop events", f"DROP TABLE {EVENTS}"),
        _s("drop steps", f"DROP TABLE {STEPS}"),
        _s("drop tasks", f"DROP TABLE {TASKS}"),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
