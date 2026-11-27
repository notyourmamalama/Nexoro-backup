# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``cn2_0001``: per-agent connection grants (SECURITY_PLAN SEC-T6). Reviewed offline
only; NOT applied.

A row means "this agent may use this connection". The executor reads it on every invocation, so
deleting the row stops the agent's next call. Same isolation as the other tenant tables: forced RLS,
policies for ``nexoro_app`` only comparing ``tenant_id`` with ``nexoro_sec.current_tenant_id()``,
exact grants, the boundary asserted inside the migration, composite ``(…_id, tenant_id)`` keys so a
grant can only join an agent and a connection of ONE tenant whatever the application does.

No UPDATE grant (a grant is made or removed, never edited); DELETE is the removal.
"""

from typing import Final

from app.connectors.sql import CONNECTIONS
from app.connectors.sql import REVISION as PREVIOUS_REVISION
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE, SCHEMA_APP, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.db.tenant_sql import CURRENT_TENANT, acl_check
from app.skills.sql import (
    _boundary_check,
    _grants,
    _no_data,
    _policy,
    _protect,
)

REVISION: Final = "cn2_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

GRANTS: Final = f"{SCHEMA_APP}.connection_agent_grants"
_AGENTS: Final = f"{SCHEMA_APP}.agents"
_INSERT = ("connection_id", "agent_id", "tenant_id", "granted_by")
POLICIES: Final = {GRANTS: ("cn2_grants", ("SELECT", "INSERT", "DELETE"))}


def policy_name(table: str, command: str) -> str:
    return f"{POLICIES[table][0]}_{command.lower()}"


_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{CURRENT_TENANT}') IS NULL
     OR pg_catalog.to_regclass('{CONNECTIONS}') IS NULL THEN
    RAISE EXCEPTION 'cn2 prerequisite: apply cn1_0001 first';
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
            "connection agent grants",
            f"CREATE TABLE {GRANTS} (\n"
            "  connection_id uuid NOT NULL,\n"
            "  agent_id uuid NOT NULL,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  granted_by uuid NOT NULL,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  PRIMARY KEY (connection_id, agent_id),\n"
            "  CONSTRAINT grants_connection_fk FOREIGN KEY (connection_id, tenant_id) "
            f"REFERENCES {CONNECTIONS} (id, tenant_id),\n"
            "  CONSTRAINT grants_agent_fk FOREIGN KEY (agent_id, tenant_id) "
            f"REFERENCES {_AGENTS} (id, tenant_id)\n"
            ")",
        ),
        _s(
            "grants: agent index",
            f"CREATE INDEX grants_agent_idx ON {GRANTS} (tenant_id, agent_id)",
        ),
        *_protect(GRANTS),
        *(_policy(GRANTS, policy_name(GRANTS, c), c) for c in POLICIES[GRANTS][1]),
        *_grants(GRANTS, _INSERT, (), delete=True),
        _s(
            "grants: privileges as intended (asserted)",
            _boundary_check(GRANTS, _INSERT, (), delete=True, tag="cn2"),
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
    """Refuses while any grant exists (removing them is a deliberate act, not a side effect)."""
    return _as(
        OWNER_ROLE,
        *_no_data(GRANTS),
        _s("drop grants", f"DROP TABLE {GRANTS}"),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
