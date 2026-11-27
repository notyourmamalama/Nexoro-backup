# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``ev1_0001``: durable task evaluations. Reviewed offline only; NOT applied.

Same isolation as the other tenant tables: forced RLS, policies for ``nexoro_app`` only comparing
``tenant_id`` with ``nexoro_sec.current_tenant_id()``, exact column grants, the boundary asserted
inside the migration, tenant-composite foreign keys.

- ``task_evaluations`` is append-only: SELECT and INSERT only. A stored result can never be edited
  or deleted by the application role, so neither a person nor an agent can rewrite a verdict.
- One row per (task, profile, configuration digest): re-evaluating the same way is idempotent, and
  different configurations coexist.
- Criteria and metrics are bounded JSON (fixed codes and counters; no payloads by construction).
"""

from typing import Final

from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE, SCHEMA_APP, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.db.tenant_sql import CURRENT_TENANT, acl_check
from app.skills.sql import _boundary_check, _grants, _no_data, _policy, _protect
from app.tasks.approval_sql import REVISION as PREVIOUS_REVISION
from app.tasks.sql import TASKS

REVISION: Final = "ev1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

EVALUATIONS: Final = f"{SCHEMA_APP}.task_evaluations"
_AGENTS: Final = f"{SCHEMA_APP}.agents"
_INSERT = (
    "id", "tenant_id", "task_id", "agent_id", "profile", "config_digest", "threshold", "verdict",
    "score", "criteria", "config", "metrics", "created_by",
)  # fmt: skip
POLICIES: Final = {EVALUATIONS: ("ev1_evaluations", ("SELECT", "INSERT"))}


def policy_name(table: str, command: str) -> str:
    return f"{POLICIES[table][0]}_{command.lower()}"


_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{CURRENT_TENANT}') IS NULL
     OR pg_catalog.to_regclass('{SCHEMA_APP}.approvals') IS NULL THEN
    RAISE EXCEPTION 'ev1 prerequisite: apply ap1_0001 first';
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
            "task evaluations",
            f"CREATE TABLE {EVALUATIONS} (\n"
            "  id uuid PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  task_id uuid NOT NULL,\n"
            "  agent_id uuid,\n"
            "  profile text NOT NULL CONSTRAINT evaluations_profile_check CHECK (profile IN ('default', 'strict', 'custom')),\n"
            "  config_digest text NOT NULL CONSTRAINT evaluations_digest_check CHECK (config_digest ~ '^[0-9a-f]{64}$'),\n"
            "  threshold smallint NOT NULL CONSTRAINT evaluations_threshold_check CHECK (threshold BETWEEN 0 AND 100),\n"
            "  verdict text NOT NULL CONSTRAINT evaluations_verdict_check CHECK (verdict IN ('pass', 'fail')),\n"
            "  score smallint NOT NULL CONSTRAINT evaluations_score_check CHECK (score BETWEEN 0 AND 100),\n"
            "  criteria jsonb NOT NULL CONSTRAINT evaluations_criteria_check "
            "CHECK (pg_catalog.jsonb_typeof(criteria) = 'array' AND pg_catalog.jsonb_array_length(criteria) <= 20 "
            "AND pg_catalog.octet_length(CAST(criteria AS text)) <= 20000),\n"
            "  config jsonb NOT NULL CONSTRAINT evaluations_config_check "
            "CHECK (pg_catalog.jsonb_typeof(config) = 'object' AND pg_catalog.octet_length(CAST(config AS text)) <= 4000),\n"
            "  metrics jsonb NOT NULL CONSTRAINT evaluations_metrics_check "
            "CHECK (pg_catalog.jsonb_typeof(metrics) = 'object' AND pg_catalog.octet_length(CAST(metrics AS text)) <= 4000),\n"
            "  created_by uuid NOT NULL,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT evaluations_once UNIQUE (tenant_id, task_id, profile, config_digest),\n"
            "  CONSTRAINT evaluations_task_fk FOREIGN KEY (task_id, tenant_id) "
            f"REFERENCES {TASKS} (id, tenant_id),\n"
            "  CONSTRAINT evaluations_agent_fk FOREIGN KEY (agent_id, tenant_id) "
            f"REFERENCES {_AGENTS} (id, tenant_id)\n"
            ")",
        ),
        _s(
            "task evaluations: agent index",
            f"CREATE INDEX evaluations_agent_idx ON {EVALUATIONS} (tenant_id, agent_id, created_at DESC)",
        ),
        *_protect(EVALUATIONS),
        *(_policy(EVALUATIONS, policy_name(EVALUATIONS, c), c) for c in POLICIES[EVALUATIONS][1]),
        *_grants(EVALUATIONS, _INSERT, (), delete=False),
        _s(
            "task evaluations: privileges as intended (asserted)",
            _boundary_check(EVALUATIONS, _INSERT, (), delete=False, tag="ev1"),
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
    """Refuses while any evaluation exists (the history would be lost)."""
    return _as(
        OWNER_ROLE,
        *_no_data(EVALUATIONS),
        _s("drop evaluations", f"DROP TABLE {EVALUATIONS}"),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
