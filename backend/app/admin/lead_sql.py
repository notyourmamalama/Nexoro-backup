# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``ad5_0001``: a client created by platform staff gets its Lead Agent in the same transaction (S5-T03).

``nexoro_admin.create_tenant`` (``ad1_0001``) is replaced, same signature and same checklist (signed context, one-use
``admin`` claim naming exactly the arguments, active platform admin, one audit row). After the tenant, its owner, status
and optional budget it now also inserts ONE agent, the platform's default Lead Agent (``coordinator`` true, tier
``worker``), its immutable version 1 and the publication of version 1, exactly what ``AgentService.create`` writes. The
claim does not change: the Lead is fixed platform content, so staff cannot choose or alter it here. The audit row gains
``lead_agent_id``. Any failure rolls the whole creation back, so a client never exists without its Lead.

Only the admin function's role receives the new rights (INSERT on three tables, tied to the signed context's tenant);
the application role gains nothing. Clients created before this migration are not changed (no Lead is added to them).

The default text equals ``tests.orchestration_world.LEAD``, which the dev seed uses (a test pins the equality)."""

from typing import Final

from app.admin.global_stop_sql import REVISION as PREVIOUS_REVISION
from app.admin.tenant_sql import _CREATE_SQL as ORIGINAL_CREATE_SQL
from app.agents.sql import TABLE as AGENTS
from app.agents.version_sql import PUBLICATIONS, VERSIONS
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import ADMIN_DEFINER_ROLE, OWNER_ROLE, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.db.tenant_sql import CLAIMS

REVISION: Final = "ad5_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

LEAD_NAME: Final = "Lead Agent"
LEAD_DESCRIPTION: Final = "Plans, routes and reviews work across your team"
LEAD_INSTRUCTIONS: Final = (
    "You are the Lead Agent of this business's AI workforce. Talk with the owner, clarify what they need, "
    "answer directly when you can, and say plainly when something needs a specialist or is not yet possible. "
    "When a specialist is better placed, use list_workforce and delegate_task, then tell the owner what you "
    "delegated; the real results come back to you afterwards. Never state a specialist's result before you have it. "
    "Be honest about what you did and did not do; never claim an action you did not take."
)
LEAD_TIER: Final = "worker"

_TENANT: Final = f"(SELECT c.tenant_id FROM {CLAIMS} AS c)"
_OWN: Final = f"tenant_id = {_TENANT}"
POLICIES: Final = (
    (AGENTS, "INSERT", None, f"{_OWN} AND coordinator"),
    (VERSIONS, "INSERT", None, f"{_OWN} AND version = 1"),
    (PUBLICATIONS, "INSERT", None, f"{_OWN} AND version = 1"),
)
GRANTS: Final = (
    (AGENTS, "INSERT (id, tenant_id, name, description, instructions, coordinator)"),
    (VERSIONS, "INSERT (agent_id, tenant_id, version, instructions, created_by, tier)"),
    (PUBLICATIONS, "INSERT (tenant_id, agent_id, version, published_by)"),
)

_AUDIT_OLD: Final = "pg_catalog.jsonb_build_object('tenant_id', p_tenant, 'owner', p_owner, 'status', p_status, 'token_limit', p_token_limit)"
_AUDIT_NEW: Final = "pg_catalog.jsonb_build_object('tenant_id', p_tenant, 'owner', p_owner, 'status', p_status, 'token_limit', p_token_limit, 'lead_agent_id', v_lead)"
_LEAD_BLOCK: Final = f"""  v_lead := pg_catalog.gen_random_uuid();
  INSERT INTO {AGENTS} (id, tenant_id, name, description, instructions, coordinator)
  VALUES (v_lead, p_tenant, $lead${LEAD_NAME}$lead$, $lead${LEAD_DESCRIPTION}$lead$, $lead${LEAD_INSTRUCTIONS}$lead$, true);
  INSERT INTO {VERSIONS} (agent_id, tenant_id, version, instructions, created_by, tier)
  VALUES (v_lead, p_tenant, 1, $lead${LEAD_INSTRUCTIONS}$lead$, v_user, '{LEAD_TIER}');
  INSERT INTO {PUBLICATIONS} (tenant_id, agent_id, version, published_by) VALUES (p_tenant, v_lead, 1, v_user);
"""


def _with_lead(sql: str) -> str:
    """The ``ad1_0001`` function with the Lead added before its audit row (asserted, so a changed original fails loudly)."""
    parts = (
        ("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION"),
        ("  v_nonce uuid;\n", "  v_nonce uuid;\n  v_lead uuid;\n"),
        ("  INSERT INTO nexoro.audit_logs", _LEAD_BLOCK + "  INSERT INTO nexoro.audit_logs"),
        (_AUDIT_OLD, _AUDIT_NEW),
    )
    for old, new in parts:
        if sql.count(old) != 1:
            raise ValueError(f"ad5: the ad1 function no longer contains exactly one of: {old[:40]}")
        sql = sql.replace(old, new, 1)
    return sql


CREATE_SQL: Final = _with_lead(ORIGINAL_CREATE_SQL)
RESTORE_SQL: Final = ORIGINAL_CREATE_SQL.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)


def policy_name(table: str, command: str) -> str:
    return f"ad5_{table.rsplit('.', 1)[-1]}_{command.lower()}"


def _policy(table: str, command: str, using: str | None, check: str | None) -> Statement:
    clauses = (f" USING ({using})" if using else "") + (f" WITH CHECK ({check})" if check else "")
    return _s(
        f"admin policy: {command.lower()} on {table}",
        f"CREATE POLICY {policy_name(table, command)} ON {table} AS PERMISSIVE FOR {command} TO {ADMIN_DEFINER_ROLE}{clauses}",
    )


def upgrade_statements() -> list[Statement]:
    out = _as(
        SEC_OWNER_ROLE,
        _s("temporary: owner may reference the claims (schema)", f"GRANT USAGE ON SCHEMA {SCHEMA_SEC} TO {OWNER_ROLE}"),
        _s("temporary: owner may reference the claims (function)", f"GRANT EXECUTE ON FUNCTION {CLAIMS} TO {OWNER_ROLE}"),
    )  # fmt: skip
    out += _as(
        OWNER_ROLE,
        *[_policy(*row) for row in POLICIES],
        *[_s(f"admin function: {what} on {table}", f"GRANT {what} ON TABLE {table} TO {ADMIN_DEFINER_ROLE}") for table, what in GRANTS],
    )  # fmt: skip
    out += _as(
        SEC_OWNER_ROLE,
        _s("revoke the temporary schema grant", f"REVOKE USAGE ON SCHEMA {SCHEMA_SEC} FROM {OWNER_ROLE}"),
        _s("revoke the temporary function grant", f"REVOKE EXECUTE ON FUNCTION {CLAIMS} FROM {OWNER_ROLE}"),
    )  # fmt: skip
    out += _as(ADMIN_DEFINER_ROLE, _s("create_tenant also creates the Lead Agent", CREATE_SQL))
    return out


def downgrade_statements() -> list[Statement]:
    out = _as(ADMIN_DEFINER_ROLE, _s("create_tenant without the Lead Agent", RESTORE_SQL))
    out += _as(
        OWNER_ROLE,
        *[_s(f"revoke from the admin function: {table}", f"REVOKE {what} ON TABLE {table} FROM {ADMIN_DEFINER_ROLE}") for table, what in GRANTS],
        *[_s(f"drop admin policy on {table}", f"DROP POLICY {policy_name(table, c)} ON {table}") for table, c, _, _ in POLICIES],
    )  # fmt: skip
    return out


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
