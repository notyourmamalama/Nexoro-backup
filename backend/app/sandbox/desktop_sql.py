# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``dk1_0001``: ``agent_desktops``, one graphical desktop bound to one agent (S7-T01).
Reviewed offline only; NOT applied.

At most ONE live desktop per (tenant, agent): a partial unique index, so two desktops for one agent
cannot exist whatever the application does. A task may be attached only if it belongs to the SAME agent
and tenant (a composite foreign key through ``tasks (id, agent_id, tenant_id)``), so one agent's
task can never use another agent's desktop. Forced RLS on the signed tenant context; exact column
grants; no DELETE; identity columns are immutable; a closed or failed row can never be changed again."""

from typing import Final

from app.admin.dispatch_sql import REVISION as PREVIOUS_REVISION
from app.agents.backfill_sql import AGENTS
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE, SCHEMA_APP, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.db.tenant_sql import CURRENT_TENANT, acl_check
from app.skills.sql import _boundary_check, _grants, _no_data, _policy, _protect
from app.tasks.sql import TASKS

REVISION: Final = "dk1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

DESKTOPS: Final = f"{SCHEMA_APP}.agent_desktops"
_TENANT = f"tenant_id = (SELECT {CURRENT_TENANT})"
STATES = ("provisioning", "ready", "busy", "resetting", "closing", "closed", "failed")
LIVE = ("provisioning", "ready", "busy", "resetting", "closing")
INSERT_COLUMNS = ("id", "tenant_id", "agent_id", "backend", "created_by")
UPDATE_COLUMNS = (
    "state", "attached_task_id", "last_health_at", "health_misses", "closed_at", "close_reason",
)  # fmt: skip
_CODE = "'^[a-z][a-z0-9_.:-]{0,99}$'"

_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{CURRENT_TENANT}') IS NULL
     OR pg_catalog.to_regclass('{TASKS}') IS NULL
     OR pg_catalog.to_regclass('{AGENTS}') IS NULL
     OR pg_catalog.to_regclass('{SCHEMA_APP}.sandbox_executions') IS NULL THEN
    RAISE EXCEPTION 'dk1 prerequisite: apply sb1_0001 and the task tables first';
  END IF;
END
$do$"""


def upgrade_statements() -> list[Statement]:
    out: list[Statement] = [_s("check prerequisites", _PREREQUISITES)]
    out += _as(
        SEC_OWNER_ROLE,
        _s("temporary: owner may reference the tenant (schema)", f"GRANT USAGE ON SCHEMA {SCHEMA_SEC} TO {OWNER_ROLE}"),
        _s("temporary: owner may reference the tenant (function)", f"GRANT EXECUTE ON FUNCTION {CURRENT_TENANT} TO {OWNER_ROLE}"),
    )  # fmt: skip
    live = ", ".join(repr(s) for s in LIVE)
    out += _as(
        OWNER_ROLE,
        _s(
            "tasks: a key that names the agent, so a desktop can be attached only to its own agent's task",
            f"CREATE UNIQUE INDEX tasks_id_agent_tenant_key ON {TASKS} (id, agent_id, tenant_id)",
        ),
        _s(
            "agent desktops (one graphical desktop bound to one agent)",
            f"CREATE TABLE {DESKTOPS} (\n"
            "  id uuid PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  agent_id uuid NOT NULL,\n"
            f"  backend text NOT NULL CONSTRAINT desktop_backend_check CHECK (backend ~ {_CODE}),\n"
            f"  state text NOT NULL DEFAULT 'provisioning' CONSTRAINT desktop_state_check CHECK (state IN ({', '.join(repr(s) for s in STATES)})),\n"
            "  attached_task_id uuid,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  last_health_at timestamptz,\n"
            "  health_misses integer NOT NULL DEFAULT 0 CONSTRAINT desktop_misses_check CHECK (health_misses >= 0),\n"
            "  closed_at timestamptz,\n"
            f"  close_reason text CONSTRAINT desktop_reason_check CHECK (close_reason IS NULL OR close_reason ~ {_CODE}),\n"
            "  created_by uuid NOT NULL,\n"
            "  CONSTRAINT desktop_closed_rule CHECK ((state IN ('closed', 'failed')) = (closed_at IS NOT NULL)),\n"
            "  CONSTRAINT desktop_attach_rule CHECK ((attached_task_id IS NOT NULL) = (state = 'busy')),\n"
            f"  CONSTRAINT desktop_agent_fk FOREIGN KEY (agent_id, tenant_id) REFERENCES {AGENTS} (id, tenant_id),\n"
            f"  CONSTRAINT desktop_task_fk FOREIGN KEY (attached_task_id, agent_id, tenant_id) REFERENCES {TASKS} (id, agent_id, tenant_id)\n"
            ")",
        ),
        _s(
            "agent desktops: one live desktop per agent",
            f"CREATE UNIQUE INDEX desktop_one_live_per_agent ON {DESKTOPS} (tenant_id, agent_id) WHERE state IN ({live})",
        ),
        *_protect(DESKTOPS),
        _policy(DESKTOPS, "dk1_desktops_select", "SELECT"),
        _policy(DESKTOPS, "dk1_desktops_insert", "INSERT"),
        _s(
            "agent desktops: only a live row can be updated, and it stays in the tenant",
            f"CREATE POLICY dk1_desktops_update ON {DESKTOPS} AS PERMISSIVE FOR UPDATE TO {APP_ROLE} "
            f"USING ({_TENANT} AND state IN ({live})) WITH CHECK ({_TENANT})",
        ),
        *_grants(DESKTOPS, INSERT_COLUMNS, UPDATE_COLUMNS, delete=False),
        _s(
            "agent desktops: privileges as intended (asserted)",
            _boundary_check(DESKTOPS, INSERT_COLUMNS, UPDATE_COLUMNS, delete=False, tag="dk1"),
        ),
    )
    out += _as(
        SEC_OWNER_ROLE,
        _s("revoke the temporary schema grant", f"REVOKE USAGE ON SCHEMA {SCHEMA_SEC} FROM {OWNER_ROLE}"),
        _s("revoke the temporary function grant", f"REVOKE EXECUTE ON FUNCTION {CURRENT_TENANT} FROM {OWNER_ROLE}"),
        _s("current_tenant_id: owner and application only (asserted)", acl_check(CURRENT_TENANT, (APP_ROLE,), SEC_OWNER_ROLE)),
    )  # fmt: skip
    return out


def downgrade_statements() -> list[Statement]:
    """Refuses while any desktop is recorded."""
    return _as(
        OWNER_ROLE,
        *_no_data(DESKTOPS),
        _s("drop agent desktops", f"DROP TABLE {DESKTOPS}"),
        _s("drop the tasks key", f"DROP INDEX {SCHEMA_APP}.tasks_id_agent_tenant_key"),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
