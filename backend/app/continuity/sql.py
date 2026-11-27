# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``st1_0001``: ``task_handovers``, the append-only working record of where a task stands.
Reviewed offline only; NOT applied.

Existing records stay the source of truth (tasks, steps, events, outputs, memories). This table holds
only what they cannot: a structured checkpoint (objective, completed work as step references,
decisions with rationale, findings with evidence references, remaining work, next action,
uncertainties). It is never a fact: it has no verification column and the context labels it a
working record.

Same isolation as every tenant table: forced RLS, policies for ``nexoro_app`` on the signed tenant
context, exact column grants, tenant-composite foreign keys (to the task, and to the pinned agent
version when there is one). INSERT only: ``nexoro_app`` has no UPDATE and no DELETE.
"""

from typing import Final

from app.agents.backfill_sql import REVISION as PREVIOUS_REVISION
from app.agents.version_sql import VERSIONS
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE, SCHEMA_APP, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.db.tenant_sql import CURRENT_TENANT, acl_check
from app.skills.sql import _boundary_check, _grants, _no_data, _policy, _protect
from app.tasks.sql import TASKS

REVISION: Final = "st1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

HANDOVERS: Final = f"{SCHEMA_APP}.task_handovers"
_INSERT = (
    "tenant_id", "task_id", "attempt", "agent_id", "agent_version", "source", "state", "created_by",
)  # fmt: skip
POLICIES: Final = {HANDOVERS: ("st1_handovers", ("SELECT", "INSERT"))}

_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{CURRENT_TENANT}') IS NULL
     OR pg_catalog.to_regclass('{TASKS}') IS NULL
     OR pg_catalog.to_regclass('{VERSIONS}') IS NULL THEN
    RAISE EXCEPTION 'st1 prerequisite: apply av2_0001 first';
  END IF;
END
$do$"""


def policy_name(table: str, command: str) -> str:
    return f"{POLICIES[table][0]}_{command.lower()}"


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
            "task handovers (append-only working record)",
            f"CREATE TABLE {HANDOVERS} (\n"
            "  seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  task_id uuid NOT NULL,\n"
            "  attempt integer NOT NULL CONSTRAINT task_handovers_attempt_check CHECK (attempt >= 0),\n"
            "  agent_id uuid,\n"
            "  agent_version integer,\n"
            "  source text NOT NULL CONSTRAINT task_handovers_source_check CHECK (source IN ('derived', 'recorded')),\n"
            "  state jsonb NOT NULL CONSTRAINT task_handovers_state_check "
            "CHECK (pg_catalog.jsonb_typeof(state) = 'object' AND pg_catalog.octet_length(CAST(state AS text)) <= 20000),\n"
            "  created_by uuid NOT NULL,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT task_handovers_pin_rule CHECK (agent_version IS NULL OR agent_id IS NOT NULL),\n"
            "  CONSTRAINT task_handovers_task_fk FOREIGN KEY (task_id, tenant_id) "
            f"REFERENCES {TASKS} (id, tenant_id),\n"
            "  CONSTRAINT task_handovers_version_fk FOREIGN KEY (agent_id, agent_version, tenant_id) "
            f"REFERENCES {VERSIONS} (agent_id, version, tenant_id)\n"
            ")",
        ),
        _s(
            "task handovers: newest-first index",
            f"CREATE INDEX task_handovers_task_idx ON {HANDOVERS} (tenant_id, task_id, seq DESC)",
        ),
        *_protect(HANDOVERS),
        *(_policy(HANDOVERS, policy_name(HANDOVERS, c), c) for c in POLICIES[HANDOVERS][1]),
        *_grants(HANDOVERS, _INSERT, (), delete=False),
        _s(
            "task handovers: privileges as intended (asserted)",
            _boundary_check(HANDOVERS, _INSERT, (), delete=False, tag="st1"),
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
    """Refuses while any handover exists."""
    return _as(
        OWNER_ROLE,
        *_no_data(HANDOVERS),
        _s("drop handovers", f"DROP TABLE {HANDOVERS}"),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
