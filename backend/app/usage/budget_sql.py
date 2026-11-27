# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``bg1_0001``: hierarchical token budgets and atomic reservations. Reviewed offline only;
NOT applied.

- ``token_budgets``: an optional TOKEN limit per tenant or per agent (lifetime, no period). No row
  means unlimited at that scope. ``nexoro_app`` may insert, change ONLY the limit, and delete.
- ``token_reservations``: tokens held for one model call before it is made, unique per (tenant, key)
  so a retry replays instead of reserving twice. ``nexoro_app`` inserts, and later updates only the
  settlement columns (actual tokens, status, settled_at, release reason); never deletes.
- ``platform_counters``: ONE row of AGGREGATE numbers for the whole platform limit. It is
  deliberately NOT tenant scoped (no tenant column, no RLS): it holds only two totals and no tenant
  data, and every tenant's reservation must be able to move the same counter.
- Used tokens of a tenant or agent come from the EXISTING ledger ``usage_records``; one index serves
  those sums.

The downgrade refuses while any budget, reservation or non-zero platform counter exists."""

from typing import Final

from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE, SCHEMA_APP, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _NOBODY, _as, _s
from app.db.tenant_sql import CURRENT_TENANT, acl_check
from app.memory.conversation_sql import REVISION as PREVIOUS_REVISION
from app.skills.sql import _boundary_check, _grants, _policy, _protect
from app.tasks.sql import TASKS
from app.usage.sql import RECORDS

REVISION: Final = "bg1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

BUDGETS: Final = f"{SCHEMA_APP}.token_budgets"
RESERVATIONS: Final = f"{SCHEMA_APP}.token_reservations"
COUNTERS: Final = f"{SCHEMA_APP}.platform_counters"
_AGENTS: Final = f"{SCHEMA_APP}.agents"

BUDGET_INSERT: Final = ("tenant_id", "scope", "agent_id", "token_limit", "created_by")
BUDGET_UPDATE: Final = ("token_limit", "updated_at")
RESERVATION_INSERT: Final = (
    "id", "tenant_id", "idempotency_key", "task_id", "agent_id", "step_id", "attempt", "turn",
    "tokens", "platform", "expires_at",
)  # fmt: skip
RESERVATION_UPDATE: Final = ("actual_tokens", "status", "settled_at", "release_reason")
COUNTER_COLUMNS: Final = ("reserved_tokens", "used_tokens")
STATUSES: Final = ("reserved", "committed", "released")
MAX_LIMIT: Final = 10**12

POLICIES: Final = {
    BUDGETS: ("bg1_budgets", ("SELECT", "INSERT", "UPDATE", "DELETE")),
    RESERVATIONS: ("bg1_reservations", ("SELECT", "INSERT", "UPDATE")),
}
_STATUSES_SQL = ", ".join(f"'{s}'" for s in STATUSES)

_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{CURRENT_TENANT}') IS NULL
     OR pg_catalog.to_regclass('{TASKS}') IS NULL
     OR pg_catalog.to_regclass('{_AGENTS}') IS NULL
     OR pg_catalog.to_regclass('{RECORDS}') IS NULL
     OR pg_catalog.to_regclass('{SCHEMA_APP}.conversation_events') IS NULL THEN
    RAISE EXCEPTION 'bg1 prerequisite: apply cv1_0001 first';
  END IF;
END
$do$"""

_DOWNGRADE_GUARD = f"""DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM {BUDGETS})
     OR EXISTS (SELECT 1 FROM {RESERVATIONS})
     OR EXISTS (SELECT 1 FROM {COUNTERS} WHERE reserved_tokens <> 0 OR used_tokens <> 0) THEN
    RAISE EXCEPTION 'bg1 downgrade refused: token budgets, reservations or platform counters exist';
  END IF;
END
$do$"""


def policy_name(table: str, command: str) -> str:
    return f"{POLICIES[table][0]}_{command.lower()}"


def _policies(table: str) -> list[Statement]:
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
    out += _as(
        OWNER_ROLE,
        _s(
            "token budgets (optional per-tenant and per-agent limits)",
            f"CREATE TABLE {BUDGETS} (\n"
            "  seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  scope text NOT NULL CONSTRAINT token_budgets_scope_check CHECK (scope IN ('tenant', 'agent')),\n"
            "  agent_id uuid,\n"
            f"  token_limit bigint NOT NULL CONSTRAINT token_budgets_limit_check CHECK (token_limit > 0 AND token_limit <= {MAX_LIMIT}),\n"
            "  created_by uuid NOT NULL,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT token_budgets_agent_rule CHECK ((scope = 'agent') = (agent_id IS NOT NULL)),\n"
            "  CONSTRAINT token_budgets_agent_fk FOREIGN KEY (agent_id, tenant_id) "
            f"REFERENCES {_AGENTS} (id, tenant_id)\n"
            ")",
        ),
        _s(
            "token budgets: one tenant limit per tenant",
            f"CREATE UNIQUE INDEX token_budgets_tenant_key ON {BUDGETS} (tenant_id) WHERE scope = 'tenant'",
        ),
        _s(
            "token budgets: one agent limit per agent",
            f"CREATE UNIQUE INDEX token_budgets_agent_key ON {BUDGETS} (tenant_id, agent_id) WHERE scope = 'agent'",
        ),
        *_protect(BUDGETS),
        *_policies(BUDGETS),
        *_grants(BUDGETS, BUDGET_INSERT, BUDGET_UPDATE, delete=True),
        _s(
            "token budgets: privileges as intended (asserted)",
            _boundary_check(BUDGETS, BUDGET_INSERT, BUDGET_UPDATE, delete=True, tag="bg1"),
        ),
        _s(
            "token reservations (tokens held for one model call)",
            f"CREATE TABLE {RESERVATIONS} (\n"
            "  id uuid PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  idempotency_key text NOT NULL CONSTRAINT token_reservations_key_check CHECK (idempotency_key ~ '^[A-Za-z0-9._:-]{1,200}$'),\n"
            "  task_id uuid NOT NULL,\n"
            "  agent_id uuid NOT NULL,\n"
            "  step_id uuid NOT NULL,\n"
            "  attempt integer NOT NULL CONSTRAINT token_reservations_attempt_check CHECK (attempt >= 1),\n"
            "  turn integer NOT NULL CONSTRAINT token_reservations_turn_check CHECK (turn >= 0),\n"
            "  tokens bigint NOT NULL CONSTRAINT token_reservations_tokens_check CHECK (tokens > 0),\n"
            "  actual_tokens bigint CONSTRAINT token_reservations_actual_check CHECK (actual_tokens >= 0),\n"
            f"  status text NOT NULL DEFAULT 'reserved' CONSTRAINT token_reservations_status_check CHECK (status IN ({_STATUSES_SQL})),\n"
            "  platform boolean NOT NULL,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  expires_at timestamptz NOT NULL,\n"
            "  settled_at timestamptz,\n"
            "  release_reason text CONSTRAINT token_reservations_reason_check CHECK (pg_catalog.char_length(release_reason) BETWEEN 1 AND 100),\n"
            "  CONSTRAINT token_reservations_settled_rule CHECK ((status = 'reserved') = (settled_at IS NULL)),\n"
            "  CONSTRAINT token_reservations_actual_rule CHECK ((status = 'committed') = (actual_tokens IS NOT NULL)),\n"
            "  CONSTRAINT token_reservations_key_once UNIQUE (tenant_id, idempotency_key),\n"
            f"  CONSTRAINT token_reservations_task_fk FOREIGN KEY (task_id, tenant_id) REFERENCES {TASKS} (id, tenant_id),\n"
            f"  CONSTRAINT token_reservations_agent_fk FOREIGN KEY (agent_id, tenant_id) REFERENCES {_AGENTS} (id, tenant_id)\n"
            ")",
        ),
        _s(
            "token reservations: open and expiring index",
            f"CREATE INDEX token_reservations_status_idx ON {RESERVATIONS} (tenant_id, status, expires_at)",
        ),
        _s(
            "token reservations: agent index",
            f"CREATE INDEX token_reservations_agent_idx ON {RESERVATIONS} (tenant_id, agent_id, status)",
        ),
        *_protect(RESERVATIONS),
        *_policies(RESERVATIONS),
        *_grants(RESERVATIONS, RESERVATION_INSERT, RESERVATION_UPDATE, delete=False),
        _s(
            "token reservations: privileges as intended (asserted)",
            _boundary_check(
                RESERVATIONS, RESERVATION_INSERT, RESERVATION_UPDATE, delete=False, tag="bg1"
            ),
        ),
        _s(
            "usage records: index for the per-tenant and per-agent token sums",
            f"CREATE INDEX usage_budget_idx ON {RECORDS} (tenant_id, category, agent_id) INCLUDE (quantity)",
        ),
        _s(
            "platform counters (ONE row of aggregate totals; deliberately not tenant scoped)",
            f"CREATE TABLE {COUNTERS} (\n"
            "  id boolean PRIMARY KEY DEFAULT true CONSTRAINT platform_counters_single CHECK (id),\n"
            "  reserved_tokens bigint NOT NULL DEFAULT 0 CONSTRAINT platform_counters_reserved_check CHECK (reserved_tokens >= 0),\n"
            "  used_tokens bigint NOT NULL DEFAULT 0 CONSTRAINT platform_counters_used_check CHECK (used_tokens >= 0)\n"
            ")",
        ),
        _s(f"{COUNTERS}: nobody by default", f"REVOKE ALL ON TABLE {COUNTERS} FROM {_NOBODY}"),
        *_grants(COUNTERS, COUNTER_COLUMNS, COUNTER_COLUMNS, delete=False),
        _s(
            "platform counters: privileges as intended (asserted)",
            _boundary_check(COUNTERS, COUNTER_COLUMNS, COUNTER_COLUMNS, delete=False, tag="bg1"),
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
    """Refuses while any budget, reservation or non-zero platform counter exists."""
    return _as(
        OWNER_ROLE,
        # forced RLS would hide every row from the owner, so the check lifts FORCE for the check only
        _s(
            "look at budgets without forced RLS",
            f"ALTER TABLE {BUDGETS} NO FORCE ROW LEVEL SECURITY",
        ),
        _s(
            "look at reservations without forced RLS",
            f"ALTER TABLE {RESERVATIONS} NO FORCE ROW LEVEL SECURITY",
        ),
        _s("refuse while budgets or reservations exist", _DOWNGRADE_GUARD),
        _s("drop reservations", f"DROP TABLE {RESERVATIONS}"),
        _s("drop budgets", f"DROP TABLE {BUDGETS}"),
        _s("drop platform counters", f"DROP TABLE {COUNTERS}"),
        _s("drop the usage sum index", f"DROP INDEX {SCHEMA_APP}.usage_budget_idx"),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
