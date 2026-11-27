# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``ap1_0001``: human approvals for sensitive actions (SECURITY_PLAN PIB-5, AGT-C2,
AGT-C3). Reviewed offline only; NOT applied.

One new table, ``approvals``, and the smallest changes the lifecycle needs in the task tables:

- ``tasks.status`` gains ``awaiting_approval`` (a task paused BEFORE its protected action), and
  ``tasks_agent_rule`` covers it. ``max_attempts`` becomes updatable (a pause is not a failed
  attempt: approving grants one more, capped at 10 by the existing CHECK).
- ``task_events.type`` gains the approval event types: decisions and state changes stay in the same
  append-only event history as everything else.
- ``task_steps`` gains ``UNIQUE (id, task_id, tenant_id)`` so an approval can point at a step with
  a tenant-composite key.

What the database itself guarantees for ``approvals``:

- It is bound to the tenant, task, step, agent, connection and tool, and to the SHA-256 of the exact
  payload (AGT-C2); the payload itself is stored so the approver is shown what will run (PI-C4).
- At most ONE open (pending, approved or rejected) approval per task and payload: a retry cannot
  pile up requests, and a rejected payload cannot be asked for again on that task. Consumed, expired
  and revoked approvals leave the index, so a later attempt needs a fresh human decision.
- ``decided_by <> requested_by``: nobody decides their own request, whatever the application does.
  ``consumed_at`` is set exactly when the status is ``consumed``.
- Application privileges are exact: INSERT of the request columns, UPDATE of the decision columns
  only (never the payload, digest, binding or requester), no DELETE. Approvals are history.
"""

from typing import Final

from app.connectors.sql import CONNECTIONS
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE, SCHEMA_APP, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.db.tenant_sql import CURRENT_TENANT, acl_check
from app.skills.sql import _boundary_check, _grants, _policy, _protect
from app.tasks.scope_sql import _INSERT as _TASK_INSERT_WITH_SCOPE
from app.tasks.scope_sql import REVISION as PREVIOUS_REVISION
from app.tasks.sql import _EVENT_TYPES, _TASK_UPDATE, EVENTS, STEPS, TASKS

REVISION: Final = "ap1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

APPROVALS: Final = f"{SCHEMA_APP}.approvals"
_AGENTS: Final = f"{SCHEMA_APP}.agents"

_APPROVAL_EVENT_TYPES: Final = (
    "task.awaiting_approval",
    "approval.requested",
    "approval.approved",
    "approval.rejected",
    "approval.consumed",
    "approval.expired",
    "approval.revoked",
)
_OLD_STATUSES = "'pending', 'queued', 'running', 'retrying', 'completed', 'failed', 'cancelled'"
_NEW_STATUSES = "'pending', 'queued', 'running', 'retrying', 'awaiting_approval', 'completed', 'failed', 'cancelled'"
_INSERT = (
    "id",
    "tenant_id",
    "task_id",
    "step_id",
    "agent_id",
    "tool_id",
    "tool_version",
    "connection_id",
    "payload",
    "payload_digest",
    "requested_by",
    "expires_at",
)
_UPDATE = ("status", "decided_by", "decided_at", "decision_reason", "consumed_at")
_TASK_UPDATE_WITH_ATTEMPTS = (*_TASK_UPDATE, "max_attempts")

POLICIES: Final = {APPROVALS: ("ap1_approvals", ("SELECT", "INSERT", "UPDATE"))}


def policy_name(table: str, command: str) -> str:
    return f"{POLICIES[table][0]}_{command.lower()}"


def _types(extra: tuple[str, ...]) -> str:
    return ", ".join(repr(t) for t in (*_EVENT_TYPES, *extra))


_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{CURRENT_TENANT}') IS NULL
     OR pg_catalog.to_regclass('{TASKS}') IS NULL
     OR pg_catalog.to_regclass('{CONNECTIONS}') IS NULL THEN
    RAISE EXCEPTION 'ap1 prerequisite: apply tsk2_0001 first';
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
            "tasks: drop the status check",
            f"ALTER TABLE {TASKS} DROP CONSTRAINT tasks_status_check",
        ),
        _s(
            "tasks: status check with awaiting_approval",
            f"ALTER TABLE {TASKS} ADD CONSTRAINT tasks_status_check CHECK (status IN ({_NEW_STATUSES}))",
        ),
        _s("tasks: drop the agent rule", f"ALTER TABLE {TASKS} DROP CONSTRAINT tasks_agent_rule"),
        _s(
            "tasks: agent rule covers awaiting_approval",
            f"ALTER TABLE {TASKS} ADD CONSTRAINT tasks_agent_rule CHECK "
            "(status NOT IN ('queued', 'running', 'retrying', 'awaiting_approval') OR agent_id IS NOT NULL)",
        ),
        _s(
            "events: drop the type check",
            f"ALTER TABLE {EVENTS} DROP CONSTRAINT task_events_type_check",
        ),
        _s(
            "events: type check with the approval events",
            f"ALTER TABLE {EVENTS} ADD CONSTRAINT task_events_type_check "
            f"CHECK (type IN ({_types(_APPROVAL_EVENT_TYPES)}))",
        ),
        _s(
            "steps: a tenant-composite key for approvals to point at",
            f"ALTER TABLE {STEPS} ADD CONSTRAINT task_steps_id_task_tenant_key UNIQUE (id, task_id, tenant_id)",
        ),
        _s(
            "tasks: max_attempts may be raised by the approval that resumes a task",
            f"GRANT UPDATE (max_attempts) ON TABLE {TASKS} TO {APP_ROLE}",
        ),
        _s(
            "tasks: privileges as intended (asserted)",
            _boundary_check(
                TASKS, _TASK_INSERT_WITH_SCOPE, _TASK_UPDATE_WITH_ATTEMPTS, delete=False, tag="ap1"
            ),
        ),
        _s(
            "approvals",
            f"CREATE TABLE {APPROVALS} (\n"
            "  id uuid PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  task_id uuid NOT NULL,\n"
            "  step_id uuid,\n"
            "  agent_id uuid NOT NULL,\n"
            "  tool_id text NOT NULL CONSTRAINT approvals_tool_check "
            "CHECK (tool_id ~ '^[a-z][a-z0-9_.-]{0,63}$'),\n"
            "  tool_version integer NOT NULL CONSTRAINT approvals_tool_version_check CHECK (tool_version >= 1),\n"
            "  connection_id uuid NOT NULL,\n"
            "  payload jsonb NOT NULL CONSTRAINT approvals_payload_check "
            "CHECK (pg_catalog.jsonb_typeof(payload) = 'object' "
            "AND pg_catalog.octet_length(CAST(payload AS text)) <= 20000),\n"
            "  payload_digest text NOT NULL CONSTRAINT approvals_digest_check CHECK (payload_digest ~ '^[0-9a-f]{64}$'),\n"
            "  status text NOT NULL DEFAULT 'pending' CONSTRAINT approvals_status_check "
            "CHECK (status IN ('pending', 'approved', 'rejected', 'consumed', 'expired', 'revoked')),\n"
            "  requested_by uuid NOT NULL,\n"
            "  decided_by uuid,\n"
            "  decided_at timestamptz,\n"
            "  decision_reason text CONSTRAINT approvals_reason_check "
            "CHECK (decision_reason IS NULL OR pg_catalog.char_length(decision_reason) <= 200),\n"
            "  consumed_at timestamptz,\n"
            "  expires_at timestamptz NOT NULL,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT approvals_separation CHECK (decided_by IS NULL OR decided_by <> requested_by),\n"
            "  CONSTRAINT approvals_decision_pair CHECK ((decided_by IS NULL) = (decided_at IS NULL)),\n"
            "  CONSTRAINT approvals_decided_rule CHECK (status NOT IN ('approved', 'rejected', 'consumed') OR decided_by IS NOT NULL),\n"
            "  CONSTRAINT approvals_consumed_rule CHECK ((status = 'consumed') = (consumed_at IS NOT NULL)),\n"
            "  CONSTRAINT approvals_expiry_rule CHECK (expires_at > created_at),\n"
            "  CONSTRAINT approvals_task_fk FOREIGN KEY (task_id, tenant_id) "
            f"REFERENCES {TASKS} (id, tenant_id),\n"
            "  CONSTRAINT approvals_step_fk FOREIGN KEY (step_id, task_id, tenant_id) "
            f"REFERENCES {STEPS} (id, task_id, tenant_id),\n"
            "  CONSTRAINT approvals_agent_fk FOREIGN KEY (agent_id, tenant_id) "
            f"REFERENCES {_AGENTS} (id, tenant_id),\n"
            "  CONSTRAINT approvals_connection_fk FOREIGN KEY (connection_id, tenant_id) "
            f"REFERENCES {CONNECTIONS} (id, tenant_id)\n"
            ")",
        ),
        _s(
            "approvals: one open approval per task and payload",
            f"CREATE UNIQUE INDEX approvals_open_payload ON {APPROVALS} (tenant_id, task_id, payload_digest) "
            "WHERE status IN ('pending', 'approved', 'rejected')",
        ),
        _s(
            "approvals: task index",
            f"CREATE INDEX approvals_task_idx ON {APPROVALS} (tenant_id, task_id)",
        ),
        _s(
            "approvals: expiry index",
            f"CREATE INDEX approvals_expiry_idx ON {APPROVALS} (tenant_id, expires_at) "
            "WHERE status IN ('pending', 'approved')",
        ),
        *_protect(APPROVALS),
        *(_policy(APPROVALS, policy_name(APPROVALS, c), c) for c in POLICIES[APPROVALS][1]),
        *_grants(APPROVALS, _INSERT, _UPDATE, delete=False),
        _s(
            "approvals: privileges as intended (asserted)",
            _boundary_check(APPROVALS, _INSERT, _UPDATE, delete=False, tag="ap1"),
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
    """Refuses while any approval, paused task or approval event exists (that history would be lost
    or violate the older checks). Forced RLS hides rows from the owner, so it is lifted for the
    look only and restored in the same transaction."""
    return _as(
        OWNER_ROLE,
        *(
            _s(f"look at {t} without forced RLS", f"ALTER TABLE {t} NO FORCE ROW LEVEL SECURITY")
            for t in (APPROVALS, TASKS, EVENTS)
        ),
        _s(
            "refuse to drop approvals and their history",
            "DO $do$\nBEGIN\n"
            f"  IF EXISTS (SELECT 1 FROM {APPROVALS})\n"
            f"     OR EXISTS (SELECT 1 FROM {TASKS} WHERE status = 'awaiting_approval')\n"
            f"     OR EXISTS (SELECT 1 FROM {EVENTS} WHERE type IN ({', '.join(repr(t) for t in _APPROVAL_EVENT_TYPES)})) THEN\n"
            "    RAISE EXCEPTION 'ap1 rollback refused: approvals or their events exist';\n  END IF;\nEND\n$do$",
        ),
        _s("drop approvals", f"DROP TABLE {APPROVALS}"),
        _s(
            "tasks: take max_attempts back",
            f"REVOKE UPDATE (max_attempts) ON TABLE {TASKS} FROM {APP_ROLE}",
        ),
        _s(
            "steps: drop the composite key",
            f"ALTER TABLE {STEPS} DROP CONSTRAINT task_steps_id_task_tenant_key",
        ),
        _s(
            "events: drop the type check",
            f"ALTER TABLE {EVENTS} DROP CONSTRAINT task_events_type_check",
        ),
        _s(
            "events: the previous type check",
            f"ALTER TABLE {EVENTS} ADD CONSTRAINT task_events_type_check CHECK (type IN ({_types(())}))",
        ),
        _s("tasks: drop the agent rule", f"ALTER TABLE {TASKS} DROP CONSTRAINT tasks_agent_rule"),
        _s(
            "tasks: the previous agent rule",
            f"ALTER TABLE {TASKS} ADD CONSTRAINT tasks_agent_rule CHECK "
            "(status NOT IN ('queued', 'running', 'retrying') OR agent_id IS NOT NULL)",
        ),
        _s(
            "tasks: drop the status check",
            f"ALTER TABLE {TASKS} DROP CONSTRAINT tasks_status_check",
        ),
        _s(
            "tasks: the previous status check",
            f"ALTER TABLE {TASKS} ADD CONSTRAINT tasks_status_check CHECK (status IN ({_OLD_STATUSES}))",
        ),
        *(
            _s(f"{t}: force RLS again", f"ALTER TABLE {t} FORCE ROW LEVEL SECURITY")
            for t in (TASKS, EVENTS)
        ),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
