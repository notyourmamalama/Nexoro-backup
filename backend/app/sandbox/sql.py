# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``sb1_0001``: ``sandbox_executions``, the audit record of each isolated worker execution.
Reviewed offline only; NOT applied.

One row per (tenant, task, attempt), written when the sandbox opens and closed exactly once. The
application role may INSERT it and UPDATE only the outcome columns, and the UPDATE policy only
admits rows that are still ``running``: once closed (or abandoned) a row can never be changed again.
No DELETE. Identity (tenant, task, attempt, worker, pinned agent version, backend, isolation, limits)
is immutable. Same isolation as every tenant table: forced RLS on the signed tenant context, exact
column grants, tenant-composite foreign keys to the task and to the pinned agent version."""

from typing import Final

from app.agents.version_sql import VERSIONS
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE, SCHEMA_APP, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.db.tenant_sql import CURRENT_TENANT, acl_check
from app.skills.sql import _boundary_check, _grants, _no_data, _policy, _protect
from app.tasks.sql import TASKS
from app.usage.sql import REVISION as PREVIOUS_REVISION

REVISION: Final = "sb1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

SANDBOXES: Final = f"{SCHEMA_APP}.sandbox_executions"
_TENANT = f"tenant_id = (SELECT {CURRENT_TENANT})"
INSERT_COLUMNS = (
    "id", "tenant_id", "task_id", "attempt", "worker", "agent_id", "agent_version", "backend",
    "isolation", "limits", "created_by",
)  # fmt: skip
UPDATE_COLUMNS = (
    "status", "outcome_code", "closed_at", "wall_ms", "steps_run", "tool_calls", "denied_calls",
    "output_bytes", "cleanup",
)  # fmt: skip
STATUSES = ("running", "completed", "failed", "timed_out", "paused", "lost_claim", "abandoned")
_CODE = "'^[a-z][a-z0-9_.:-]{0,99}$'"

_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{CURRENT_TENANT}') IS NULL
     OR pg_catalog.to_regclass('{TASKS}') IS NULL
     OR pg_catalog.to_regclass('{VERSIONS}') IS NULL
     OR pg_catalog.to_regclass('{SCHEMA_APP}.usage_records') IS NULL THEN
    RAISE EXCEPTION 'sb1 prerequisite: apply us1_0001 first';
  END IF;
END
$do$"""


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
    out += _as(
        OWNER_ROLE,
        _s(
            "sandbox executions (audit of isolated worker runs)",
            f"CREATE TABLE {SANDBOXES} (\n"
            "  id uuid PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  task_id uuid NOT NULL,\n"
            "  attempt integer NOT NULL CONSTRAINT sandbox_attempt_check CHECK (attempt >= 1),\n"
            "  worker text NOT NULL CONSTRAINT sandbox_worker_check CHECK (pg_catalog.char_length(worker) BETWEEN 1 AND 200),\n"
            "  agent_id uuid NOT NULL,\n"
            "  agent_version integer NOT NULL CONSTRAINT sandbox_version_check CHECK (agent_version >= 1),\n"
            f"  backend text NOT NULL CONSTRAINT sandbox_backend_check CHECK (backend ~ {_CODE}),\n"
            f"  isolation text NOT NULL CONSTRAINT sandbox_isolation_check CHECK (isolation ~ {_CODE}),\n"
            "  limits jsonb NOT NULL CONSTRAINT sandbox_limits_check CHECK (pg_catalog.jsonb_typeof(limits) = 'object' AND pg_catalog.octet_length(CAST(limits AS text)) <= 2000),\n"
            f"  status text NOT NULL DEFAULT 'running' CONSTRAINT sandbox_status_check CHECK (status IN ({', '.join(repr(s) for s in STATUSES)})),\n"
            f"  outcome_code text CONSTRAINT sandbox_outcome_check CHECK (outcome_code IS NULL OR outcome_code ~ {_CODE}),\n"
            "  opened_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  closed_at timestamptz,\n"
            "  wall_ms bigint NOT NULL DEFAULT 0 CONSTRAINT sandbox_wall_check CHECK (wall_ms >= 0),\n"
            "  steps_run integer NOT NULL DEFAULT 0 CONSTRAINT sandbox_steps_check CHECK (steps_run >= 0),\n"
            "  tool_calls integer NOT NULL DEFAULT 0 CONSTRAINT sandbox_calls_check CHECK (tool_calls >= 0),\n"
            "  denied_calls integer NOT NULL DEFAULT 0 CONSTRAINT sandbox_denied_check CHECK (denied_calls >= 0),\n"
            "  output_bytes bigint NOT NULL DEFAULT 0 CONSTRAINT sandbox_bytes_check CHECK (output_bytes >= 0),\n"
            "  cleanup text NOT NULL DEFAULT 'pending' CONSTRAINT sandbox_cleanup_check CHECK (cleanup IN ('pending', 'done', 'failed')),\n"
            "  created_by uuid NOT NULL,\n"
            "  CONSTRAINT sandbox_closed_rule CHECK ((status = 'running') = (closed_at IS NULL)),\n"
            "  CONSTRAINT sandbox_attempt_once UNIQUE (tenant_id, task_id, attempt),\n"
            f"  CONSTRAINT sandbox_task_fk FOREIGN KEY (task_id, tenant_id) REFERENCES {TASKS} (id, tenant_id),\n"
            f"  CONSTRAINT sandbox_version_fk FOREIGN KEY (agent_id, agent_version, tenant_id) REFERENCES {VERSIONS} (agent_id, version, tenant_id)\n"
            ")",
        ),
        _s(
            "sandbox executions: task index",
            f"CREATE INDEX sandbox_task_idx ON {SANDBOXES} (tenant_id, task_id, opened_at DESC)",
        ),
        *_protect(SANDBOXES),
        _policy(SANDBOXES, "sb1_sandboxes_select", "SELECT"),
        _policy(SANDBOXES, "sb1_sandboxes_insert", "INSERT"),
        _s(
            "sandbox executions: only a running row can be updated, and it stays in the tenant",
            f"CREATE POLICY sb1_sandboxes_update ON {SANDBOXES} AS PERMISSIVE FOR UPDATE TO {APP_ROLE} "
            f"USING ({_TENANT} AND status = 'running') WITH CHECK ({_TENANT})",
        ),
        *_grants(SANDBOXES, INSERT_COLUMNS, UPDATE_COLUMNS, delete=False),
        _s(
            "sandbox executions: privileges as intended (asserted)",
            _boundary_check(SANDBOXES, INSERT_COLUMNS, UPDATE_COLUMNS, delete=False, tag="sb1"),
        ),
    )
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
    """Refuses while any execution is recorded."""
    return _as(
        OWNER_ROLE, *_no_data(SANDBOXES), _s("drop sandbox executions", f"DROP TABLE {SANDBOXES}")
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
