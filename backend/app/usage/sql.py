# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``us1_0001``: append-only usage records and cost estimates. Reviewed offline only; NOT
applied.

- ``usage_records``: measurements. A cost column is filled ONLY with a provider-reported charge
  (``cost_basis = 'actual'``); no cost means unknown. Idempotency is a unique key per tenant, so the
  same measurement stored twice is one row. Corrections are new rows that point at the record they
  correct. Attribution is enforced by tenant-composite foreign keys: the task, the agent, and the
  pinned agent version must belong to the same tenant.
- ``usage_estimates``: derived costs, one per (record, price-book version), with the price book's
  version and source. A new price book adds a row; nothing is ever rewritten.

INSERT only for ``nexoro_app`` (no UPDATE, no DELETE), forced row-level security on the signed
tenant context, exact column grants. No payment, invoice or plan concept exists here.
"""

from typing import Final

from app.agents.version_sql import VERSIONS
from app.continuity.sql import REVISION as PREVIOUS_REVISION
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE, SCHEMA_APP, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.db.tenant_sql import CURRENT_TENANT, acl_check
from app.skills.sql import _boundary_check, _grants, _no_data, _policy, _protect
from app.tasks.sql import TASKS

REVISION: Final = "us1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

RECORDS: Final = f"{SCHEMA_APP}.usage_records"
ESTIMATES: Final = f"{SCHEMA_APP}.usage_estimates"
_AGENTS: Final = f"{SCHEMA_APP}.agents"

RECORD_INSERT = (
    "id", "tenant_id", "category", "resource_id", "provider", "quantity", "unit", "measurement",
    "source", "idempotency_key", "occurred_at", "task_id", "step_id", "execution_id", "agent_id",
    "agent_version", "cost_amount", "currency", "cost_basis", "corrects_usage_id", "provenance",
    "created_by",
)  # fmt: skip
ESTIMATE_INSERT = (
    "tenant_id", "usage_id", "amount", "currency", "unit_price", "pricing_version", "pricing_source",
)  # fmt: skip
CATEGORIES = (
    "task_execution",
    "tool_execution",
    "external_api",
    "model_input_tokens",
    "model_output_tokens",
)
POLICIES: Final = {
    RECORDS: ("us1_records", ("SELECT", "INSERT")),
    ESTIMATES: ("us1_estimates", ("SELECT", "INSERT")),
}
_CODE = "'^[a-z][a-z0-9_.:-]{0,99}$'"

_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{CURRENT_TENANT}') IS NULL
     OR pg_catalog.to_regclass('{TASKS}') IS NULL
     OR pg_catalog.to_regclass('{VERSIONS}') IS NULL
     OR pg_catalog.to_regclass('{SCHEMA_APP}.task_handovers') IS NULL THEN
    RAISE EXCEPTION 'us1 prerequisite: apply st1_0001 first';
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
            "usage records (append-only measurements)",
            f"CREATE TABLE {RECORDS} (\n"
            "  id uuid PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            f"  category text NOT NULL CONSTRAINT usage_category_check CHECK (category IN ({', '.join(repr(c) for c in CATEGORIES)})),\n"
            "  resource_id text CONSTRAINT usage_resource_check CHECK (resource_id IS NULL OR pg_catalog.char_length(resource_id) BETWEEN 1 AND 200),\n"
            f"  provider text CONSTRAINT usage_provider_check CHECK (provider IS NULL OR provider ~ {_CODE}),\n"
            "  quantity numeric(20,6) NOT NULL,\n"
            f"  unit text NOT NULL CONSTRAINT usage_unit_check CHECK (unit ~ {_CODE}),\n"
            "  measurement text NOT NULL CONSTRAINT usage_measurement_check CHECK (measurement IN ('actual', 'estimated')),\n"
            f"  source text NOT NULL CONSTRAINT usage_source_check CHECK (source ~ {_CODE}),\n"
            "  idempotency_key text NOT NULL CONSTRAINT usage_key_check CHECK (pg_catalog.char_length(idempotency_key) BETWEEN 1 AND 200),\n"
            "  occurred_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  task_id uuid,\n"
            "  step_id uuid,\n"
            "  execution_id uuid,\n"
            "  agent_id uuid,\n"
            "  agent_version integer CONSTRAINT usage_version_check CHECK (agent_version >= 1),\n"
            "  cost_amount numeric(24,10) CONSTRAINT usage_cost_check CHECK (cost_amount >= 0),\n"
            "  currency text CONSTRAINT usage_currency_check CHECK (currency ~ '^[A-Z]{3}$'),\n"
            "  cost_basis text CONSTRAINT usage_basis_check CHECK (cost_basis = 'actual'),\n"
            "  corrects_usage_id uuid,\n"
            "  provenance jsonb NOT NULL DEFAULT '{}' CONSTRAINT usage_provenance_check CHECK (pg_catalog.jsonb_typeof(provenance) = 'object' AND pg_catalog.octet_length(CAST(provenance AS text)) <= 2000),\n"
            "  created_by uuid NOT NULL,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT usage_cost_rule CHECK ((cost_amount IS NULL) = (currency IS NULL) AND (cost_amount IS NULL) = (cost_basis IS NULL)),\n"
            "  CONSTRAINT usage_agent_rule CHECK (agent_version IS NULL OR agent_id IS NOT NULL),\n"
            "  CONSTRAINT usage_quantity_rule CHECK (quantity >= 0 OR corrects_usage_id IS NOT NULL),\n"
            "  CONSTRAINT usage_key_once UNIQUE (tenant_id, idempotency_key),\n"
            "  CONSTRAINT usage_id_tenant_key UNIQUE (id, tenant_id),\n"
            f"  CONSTRAINT usage_task_fk FOREIGN KEY (task_id, tenant_id) REFERENCES {TASKS} (id, tenant_id),\n"
            f"  CONSTRAINT usage_agent_fk FOREIGN KEY (agent_id, tenant_id) REFERENCES {_AGENTS} (id, tenant_id),\n"
            f"  CONSTRAINT usage_version_fk FOREIGN KEY (agent_id, agent_version, tenant_id) REFERENCES {VERSIONS} (agent_id, version, tenant_id),\n"
            "  CONSTRAINT usage_corrects_fk FOREIGN KEY (corrects_usage_id, tenant_id) "
            f"REFERENCES {RECORDS} (id, tenant_id)\n"
            ")",
        ),
        _s(
            "usage records: time index",
            f"CREATE INDEX usage_time_idx ON {RECORDS} (tenant_id, occurred_at DESC)",
        ),
        _s(
            "usage records: task index",
            f"CREATE INDEX usage_task_idx ON {RECORDS} (tenant_id, task_id)",
        ),
        _s(
            "usage records: agent index",
            f"CREATE INDEX usage_agent_idx ON {RECORDS} (tenant_id, agent_id, agent_version)",
        ),
        *_protect(RECORDS),
        *_policies(RECORDS),
        *_grants(RECORDS, RECORD_INSERT, (), delete=False),
        _s(
            "usage records: privileges as intended (asserted)",
            _boundary_check(RECORDS, RECORD_INSERT, (), delete=False, tag="us1"),
        ),
        _s(
            "usage estimates (append-only, one per record and price-book version)",
            f"CREATE TABLE {ESTIMATES} (\n"
            "  seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  usage_id uuid NOT NULL,\n"
            "  amount numeric(30,10) NOT NULL CONSTRAINT estimates_amount_check CHECK (amount >= 0),\n"
            "  currency text NOT NULL CONSTRAINT estimates_currency_check CHECK (currency ~ '^[A-Z]{3}$'),\n"
            "  unit_price numeric(24,10) NOT NULL CONSTRAINT estimates_price_check CHECK (unit_price >= 0),\n"
            f"  pricing_version text NOT NULL CONSTRAINT estimates_version_check CHECK (pricing_version ~ {_CODE}),\n"
            "  pricing_source text NOT NULL CONSTRAINT estimates_source_check CHECK (pg_catalog.char_length(pricing_source) BETWEEN 1 AND 200),\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT estimates_once UNIQUE (tenant_id, usage_id, pricing_version),\n"
            f"  CONSTRAINT estimates_usage_fk FOREIGN KEY (usage_id, tenant_id) REFERENCES {RECORDS} (id, tenant_id)\n"
            ")",
        ),
        _s(
            "usage estimates: latest index",
            f"CREATE INDEX usage_estimates_latest_idx ON {ESTIMATES} (tenant_id, usage_id, seq DESC)",
        ),
        *_protect(ESTIMATES),
        *_policies(ESTIMATES),
        *_grants(ESTIMATES, ESTIMATE_INSERT, (), delete=False),
        _s(
            "usage estimates: privileges as intended (asserted)",
            _boundary_check(ESTIMATES, ESTIMATE_INSERT, (), delete=False, tag="us1"),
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
    """Refuses while any usage exists."""
    return _as(
        OWNER_ROLE,
        *_no_data(ESTIMATES, RECORDS),
        _s("drop estimates", f"DROP TABLE {ESTIMATES}"),
        _s("drop records", f"DROP TABLE {RECORDS}"),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
