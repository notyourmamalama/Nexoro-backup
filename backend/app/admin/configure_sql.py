# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``ad7_0001``: platform staff edit a specialist's instructions, tier and token limit and publish them as a
new version (S5-T05).

``nexoro_admin.configure_agent(tenant, agent, instructions, tier, limit_mode, token_limit)``: the checklist of the
earlier staff functions. The signed context must name an ACTIVE PLATFORM ADMIN (read from ``users``) and its ``admin``
claim must be version 1, purpose ``platform_configure_agent`` and name exactly these arguments (the instructions by
their SHA-256) plus a one-use nonce. In one transaction it writes the next immutable version (max + 1, serialised by an
advisory lock on the agent) with the instructions and tier, publishes it (what ``AgentService.publish`` writes), and
applies the per-agent token limit (``limit_mode`` keep, set or clear) in ``token_budgets``. One audit row. Returns the
new version number. Only an ACTIVE agent of that workspace is accepted. Refusals: ``42501`` not authorised, ``22023``
invalid details or unknown or retired agent.

Staff gain no standing in the workspace: rights go to the admin function's role only, tied to the signed context's
workspace (reading version numbers, versions and publications beyond 1, and the agent-scoped budget rows)."""

from typing import Final

from app.admin.specialist_sql import REVISION as PREVIOUS_REVISION
from app.admin.tenant_sql import AUDIT
from app.agents.sql import TABLE as AGENTS
from app.agents.version_sql import PUBLICATIONS, VERSIONS
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import (
    ADMIN_DEFINER_ROLE,
    APP_ROLE,
    OWNER_ROLE,
    SCHEMA_ADMIN,
    SCHEMA_SEC,
    SEC_OWNER_ROLE,
)
from app.db.principal_sql import _NOBODY, _USERS, _as, _s
from app.db.tenant_sql import CLAIMS, acl_check
from app.usage.budget_sql import BUDGETS, MAX_LIMIT

REVISION: Final = "ad7_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

PURPOSE: Final = "platform_configure_agent"
VERSION: Final = 1
FN: Final = f"{SCHEMA_ADMIN}.configure_agent(uuid, uuid, text, text, text, bigint)"

_TENANT: Final = f"(SELECT c.tenant_id FROM {CLAIMS} AS c)"
_OWN: Final = f"tenant_id = {_TENANT}"
_AGENT_BUDGET: Final = f"{_OWN} AND scope = 'agent'"
POLICIES: Final = (
    (VERSIONS, "SELECT", _OWN, None),
    (VERSIONS, "INSERT", None, f"{_OWN} AND version > 1"),
    (PUBLICATIONS, "INSERT", None, f"{_OWN} AND version > 1"),
    (BUDGETS, "SELECT", _AGENT_BUDGET, None),
    (BUDGETS, "INSERT", None, _AGENT_BUDGET),
    (BUDGETS, "UPDATE", _AGENT_BUDGET, _AGENT_BUDGET),
    (BUDGETS, "DELETE", _AGENT_BUDGET, None),
)
GRANTS: Final = (
    (VERSIONS, "SELECT (agent_id, tenant_id, version)"),
    (
        BUDGETS,
        "SELECT (tenant_id, scope, agent_id), INSERT (agent_id), UPDATE (token_limit, updated_at), DELETE",
    ),
)


def policy_name(table: str, command: str) -> str:
    return f"ad7_{table.rsplit('.', 1)[-1]}_{command.lower()}"


def _refuse(code: str, why: str) -> str:
    return f"RAISE EXCEPTION USING ERRCODE = '{code}', MESSAGE = 'ad7: {why}';"


def _sha(column: str) -> str:
    return f"pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to({column}, 'UTF8')), 'hex')"


_SQL = f"""CREATE FUNCTION {FN.split("(")[0]}(p_tenant uuid, p_agent uuid, p_instructions text, p_tier text, p_limit_mode text, p_token_limit bigint) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
  v_user uuid;
  v_tenant uuid;
  v_part text;
  v_claim jsonb;
  v_nonce uuid;
  v_version integer;
BEGIN
  SELECT c.user_id, c.tenant_id INTO v_user, v_tenant FROM {CLAIMS} AS c;
  IF NOT FOUND OR v_tenant IS DISTINCT FROM p_tenant THEN
    {_refuse("42501", "no signed context for this workspace")}
  END IF;
  v_part := pg_catalog.translate(pg_catalog.split_part(pg_catalog.current_setting('app.ctx', true), '.', 2), '-_', '+/');
  v_claim := pg_catalog.convert_from(pg_catalog.decode(
    pg_catalog.rpad(v_part, (pg_catalog.length(v_part) + 3) / 4 * 4, '='), 'base64'), 'UTF8')::jsonb->'admin';
  IF v_claim IS NULL OR pg_catalog.jsonb_typeof(v_claim) <> 'object'
     OR v_claim->'v' IS DISTINCT FROM pg_catalog.to_jsonb({VERSION})
     OR v_claim->>'purpose' IS DISTINCT FROM '{PURPOSE}'
     OR v_claim->>'tenant' IS DISTINCT FROM p_tenant::text
     OR v_claim->>'agent' IS DISTINCT FROM p_agent::text
     OR v_claim->>'tier' IS DISTINCT FROM p_tier
     OR v_claim->>'limit_mode' IS DISTINCT FROM p_limit_mode
     OR v_claim->>'token_limit' IS DISTINCT FROM p_token_limit::text
     OR v_claim->>'instructions_sha256' IS DISTINCT FROM {_sha("p_instructions")}
     OR v_claim->>'nonce' IS NULL THEN
    {_refuse("42501", "no signed authorisation for this change")}
  END IF;
  v_nonce := (v_claim->>'nonce')::uuid;
  PERFORM 1 FROM {_USERS} WHERE id = v_user AND is_active AND is_platform_admin;
  IF NOT FOUND THEN
    {_refuse("42501", "not an active platform administrator")}
  END IF;
  IF p_agent IS NULL
     OR p_instructions IS NULL OR pg_catalog.btrim(p_instructions) = '' OR pg_catalog.char_length(p_instructions) > 8000
     OR p_tier IS NULL OR p_tier NOT IN ('nano', 'worker', 'boss')
     OR p_limit_mode IS NULL OR p_limit_mode NOT IN ('keep', 'set', 'clear')
     OR (p_limit_mode = 'set') <> (p_token_limit IS NOT NULL)
     OR (p_token_limit IS NOT NULL AND (p_token_limit < 1 OR p_token_limit > {MAX_LIMIT})) THEN
    {_refuse("22023", "invalid details")}
  END IF;
  PERFORM 1 FROM {AGENTS} AS a WHERE a.tenant_id = p_tenant AND a.id = p_agent AND a.lifecycle = 'active';
  IF NOT FOUND THEN
    {_refuse("22023", "no such active agent in this workspace")}
  END IF;
  PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(p_agent::text, 0));
  SELECT COALESCE(pg_catalog.max(v.version), 0) + 1 INTO v_version FROM {VERSIONS} AS v WHERE v.tenant_id = p_tenant AND v.agent_id = p_agent;
  INSERT INTO {VERSIONS} (agent_id, tenant_id, version, instructions, created_by, tier)
  VALUES (p_agent, p_tenant, v_version, p_instructions, v_user, p_tier);
  INSERT INTO {PUBLICATIONS} (tenant_id, agent_id, version, published_by) VALUES (p_tenant, p_agent, v_version, v_user);
  IF p_limit_mode = 'clear' THEN
    DELETE FROM {BUDGETS} WHERE tenant_id = p_tenant AND scope = 'agent' AND agent_id = p_agent;
  ELSIF p_limit_mode = 'set' THEN
    UPDATE {BUDGETS} SET token_limit = p_token_limit, updated_at = pg_catalog.now() WHERE tenant_id = p_tenant AND scope = 'agent' AND agent_id = p_agent;
    IF NOT FOUND THEN
      INSERT INTO {BUDGETS} (tenant_id, scope, agent_id, token_limit, created_by) VALUES (p_tenant, 'agent', p_agent, p_token_limit, v_user);
    END IF;
  END IF;
  INSERT INTO {AUDIT} (admin_user_id, function, detail, nonce)
  VALUES (v_user, 'configure_agent', pg_catalog.jsonb_build_object('tenant_id', p_tenant, 'agent_id', p_agent, 'version', v_version, 'tier', p_tier, 'limit_mode', p_limit_mode, 'token_limit', p_token_limit), v_nonce);
  RETURN v_version;
END
$fn$"""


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
    out += _as(
        ADMIN_DEFINER_ROLE,
        _s("configure_agent", _SQL),
        _s("configure_agent: nobody by default", f"REVOKE ALL ON FUNCTION {FN} FROM {_NOBODY}"),
        _s("configure_agent: the application role", f"GRANT EXECUTE ON FUNCTION {FN} TO {APP_ROLE}"),
        _s("configure_agent: privileges (asserted)", acl_check(FN, (APP_ROLE,), ADMIN_DEFINER_ROLE)),
    )  # fmt: skip
    return out


def downgrade_statements() -> list[Statement]:
    out = _as(ADMIN_DEFINER_ROLE, _s("drop configure_agent", f"DROP FUNCTION {FN}"))
    out += _as(
        OWNER_ROLE,
        *[_s(f"revoke from the admin function: {table}", f"REVOKE {what} ON TABLE {table} FROM {ADMIN_DEFINER_ROLE}") for table, what in GRANTS],
        *[_s(f"drop admin policy on {table}", f"DROP POLICY {policy_name(table, c)} ON {table}") for table, c, _, _ in POLICIES],
    )  # fmt: skip
    return out


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
