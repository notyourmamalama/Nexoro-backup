# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``ad3_0001``: platform staff stop and resume ONE agent (S5-T11, slice 2: agent-level stop).

* ``nexoro.agents.staff_stopped`` (default false): the staff stop, separate from the client's own ``enabled`` switch, so
  a resume never undoes what the client chose and the client can never lift a staff stop (the application role has no
  UPDATE on the column and no INSERT of it).
* ``nexoro_admin.set_agent_stop(tenant, agent, stopped, reason)``: the checklist of ``ad1_0001`` and ``ad2_0001``. The
  signed context must name an ACTIVE PLATFORM ADMIN (read from ``users``), and its ``admin`` claim must be version 1,
  purpose ``platform_set_agent_stop`` and name exactly these arguments (the reason included) plus a one-use nonce.
  A non-empty reason is required. One ``audit_logs`` row (from, to, reason, tasks stopped) is written in the same
  transaction. Stopping ALSO ends that agent's ``running`` tasks in the same transaction as ``failed`` with the code
  ``agent_stopped`` (steps closed, one ``task.failed`` event each, the staff user as actor); the agent's queued and
  retrying tasks wait untouched and are claimable again after the resume. Other agents are never touched. ``failed`` is
  final: a person starts a stopped task again. Unlike a suspended tenant the tenant context still works, so workers
  read the flag themselves; the tenant stop (``ad2_0001``) keeps precedence because a suspended tenant's context is
  refused before any agent is looked at.

Refusals: ``42501`` not authorised, ``22023`` bad argument or unknown agent."""

from typing import Final

from app.admin.status_sql import REVISION as PREVIOUS_REVISION
from app.admin.tenant_sql import AUDIT
from app.agents.sql import TABLE as AGENTS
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
from app.tasks.sql import EVENTS, STEPS, TASKS

REVISION: Final = "ad3_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

PURPOSE: Final = "platform_set_agent_stop"
VERSION: Final = 1
MAX_REASON: Final = 500
STOP_CODE: Final = "agent_stopped"
SET_FN: Final = f"{SCHEMA_ADMIN}.set_agent_stop(uuid, uuid, boolean, text)"

_TENANT: Final = f"(SELECT c.tenant_id FROM {CLAIMS} AS c)"
_OWN: Final = f"tenant_id = {_TENANT}"
POLICIES: Final = (
    (AGENTS, "SELECT", _OWN, None),
    (AGENTS, "UPDATE", _OWN, _OWN),
)
GRANTS: Final = ((AGENTS, "SELECT (id, tenant_id, staff_stopped), UPDATE (staff_stopped)"),)


def policy_name(table: str, command: str) -> str:
    return f"ad3_{table.rsplit('.', 1)[-1]}_{command.lower()}"


def _refuse(code: str, why: str) -> str:
    return f"RAISE EXCEPTION USING ERRCODE = '{code}', MESSAGE = 'ad3: {why}';"


_SET_SQL = f"""CREATE FUNCTION {SET_FN.split("(")[0]}(p_tenant uuid, p_agent uuid, p_stopped boolean, p_reason text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
  v_user uuid;
  v_tenant uuid;
  v_part text;
  v_claim jsonb;
  v_nonce uuid;
  v_old boolean;
  v_stopped integer := 0;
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
     OR v_claim->'stopped' IS DISTINCT FROM pg_catalog.to_jsonb(p_stopped)
     OR v_claim->>'reason' IS DISTINCT FROM p_reason
     OR v_claim->>'nonce' IS NULL THEN
    {_refuse("42501", "no signed authorisation for this change")}
  END IF;
  v_nonce := (v_claim->>'nonce')::uuid;
  PERFORM 1 FROM {_USERS} WHERE id = v_user AND is_active AND is_platform_admin;
  IF NOT FOUND THEN
    {_refuse("42501", "not an active platform administrator")}
  END IF;
  IF p_agent IS NULL OR p_stopped IS NULL
     OR p_reason IS NULL OR pg_catalog.btrim(p_reason) = '' OR pg_catalog.length(p_reason) > {MAX_REASON} THEN
    {_refuse("22023", "an agent, stopped or not, and a reason are required")}
  END IF;
  SELECT a.staff_stopped INTO v_old FROM {AGENTS} AS a WHERE a.id = p_agent AND a.tenant_id = p_tenant;
  IF NOT FOUND THEN
    {_refuse("22023", "unknown agent")}
  END IF;
  UPDATE {AGENTS} SET staff_stopped = p_stopped WHERE id = p_agent AND tenant_id = p_tenant;
  IF p_stopped THEN
    WITH ended AS (
      UPDATE {TASKS} SET status = 'failed', error_code = '{STOP_CODE}',
        error_message = 'stopped: this agent was stopped by Nexoro staff',
        completed_at = pg_catalog.now(), claimed_by = NULL, claim_expires_at = NULL, updated_at = pg_catalog.now()
      WHERE tenant_id = p_tenant AND agent_id = p_agent AND status = 'running' RETURNING id, agent_id, attempts
    ), closed AS (
      UPDATE {STEPS} SET status = 'cancelled', completed_at = pg_catalog.now()
      WHERE tenant_id = p_tenant AND status IN ('pending', 'running') AND task_id IN (SELECT e.id FROM ended AS e)
      RETURNING 1
    ), logged AS (
      INSERT INTO {EVENTS} (tenant_id, task_id, type, agent_id, actor_id, data)
      SELECT p_tenant, e.id, 'task.failed', e.agent_id, v_user,
             pg_catalog.jsonb_build_object('attempt', e.attempts::text, 'error_code', '{STOP_CODE}')
      FROM ended AS e RETURNING 1
    )
    SELECT pg_catalog.count(*) INTO v_stopped FROM ended;
  END IF;
  INSERT INTO {AUDIT} (admin_user_id, function, detail, nonce)
  VALUES (v_user, 'set_agent_stop', pg_catalog.jsonb_build_object('tenant_id', p_tenant, 'agent_id', p_agent, 'from', v_old, 'to', p_stopped, 'reason', p_reason, 'tasks_stopped', v_stopped), v_nonce);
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
        OWNER_ROLE,
        _s("agents: the staff stop (existing agents are not stopped)", f"ALTER TABLE {AGENTS} ADD COLUMN staff_stopped boolean NOT NULL DEFAULT false"),
    )  # fmt: skip
    out += _as(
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
        _s("set_agent_stop", _SET_SQL),
        _s("set_agent_stop: nobody by default", f"REVOKE ALL ON FUNCTION {SET_FN} FROM {_NOBODY}"),
        _s("set_agent_stop: the application role", f"GRANT EXECUTE ON FUNCTION {SET_FN} TO {APP_ROLE}"),
        _s("set_agent_stop: privileges (asserted)", acl_check(SET_FN, (APP_ROLE,), ADMIN_DEFINER_ROLE)),
    )  # fmt: skip
    return out


def downgrade_statements() -> list[Statement]:
    out = _as(ADMIN_DEFINER_ROLE, _s("drop set_agent_stop", f"DROP FUNCTION {SET_FN}"))
    out += _as(
        OWNER_ROLE,
        *[_s(f"drop admin policy on {table}", f"DROP POLICY {policy_name(table, c)} ON {table}") for table, c, _, _ in POLICIES],
        _s("revoke from the admin function: agents", f"REVOKE SELECT (id, tenant_id, staff_stopped), UPDATE (staff_stopped) ON TABLE {AGENTS} FROM {ADMIN_DEFINER_ROLE}"),
        _s("agents: drop the staff stop", f"ALTER TABLE {AGENTS} DROP COLUMN staff_stopped"),
    )  # fmt: skip
    return out


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
