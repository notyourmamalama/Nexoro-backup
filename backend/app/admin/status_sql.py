# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``ad2_0001``: platform staff suspend and resume one workspace (S5-T11, slice 1: tenant-level stop).

* ``nexoro_admin.set_tenant_status(tenant, status, reason)``: same checklist as ``ad1_0001``. The signed context must
  name an ACTIVE PLATFORM ADMIN (read from ``users``, never a token claim), its ``admin`` claim must be version 1,
  purpose ``platform_set_tenant_status`` and name exactly these arguments (the reason included) plus a one-use nonce.
  The reason must be non-empty. One ``audit_logs`` row (from, to, reason) is written in the same transaction. The
  function's role can read only the signed tenant and change only its ``status``. Suspending ALSO ends the tenant's
  ``running`` tasks in the same transaction, as ``failed`` with the code ``tenant_suspended`` (steps closed, one
  ``task.failed`` event each, the staff user as actor). A suspended tenant's own database context is refused by
  ``nexoro_sec.current_tenant_id()`` for every tenant table, so a worker can write nothing for it; this function is
  the only place the distinct outcome can be recorded, and it records it atomically with the suspend. The tasks are
  never retried by themselves (``failed`` is final); a person starts them again after the resume.
* ``nexoro_auth.tenant_suspended()``: a boolean the application role may call, true when the signed tenant exists, is
  visible to the signed user (a member) and is not ``active``. The workers use it to refuse claims and to stop a
  running task (``nexoro_app`` reads no identity table itself). A tenant the signed user cannot see is NOT reported
  suspended: only members run tasks, and the dispatcher has already refused anyone else.

Refusals: ``42501`` not authorised, ``22023`` bad argument or unknown workspace."""

from typing import Final

from app.admin.tenant_sql import AUDIT
from app.admin.tenant_sql import REVISION as PREVIOUS_REVISION
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import (
    ADMIN_DEFINER_ROLE,
    APP_ROLE,
    AUTH_DEFINER_ROLE,
    OWNER_ROLE,
    SCHEMA_ADMIN,
    SCHEMA_AUTH,
    SCHEMA_SEC,
    SEC_OWNER_ROLE,
)
from app.db.principal_sql import _NOBODY, _TENANTS, _USERS, _as, _s
from app.db.tenant_sql import CLAIMS, acl_check
from app.tasks.sql import EVENTS, STEPS, TASKS

REVISION: Final = "ad2_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

PURPOSE: Final = "platform_set_tenant_status"
VERSION: Final = 1
MAX_REASON: Final = 500
SET_FN: Final = f"{SCHEMA_ADMIN}.set_tenant_status(uuid, text, text)"
SUSPENDED_FN: Final = f"{SCHEMA_AUTH}.tenant_suspended()"

_TENANT: Final = f"(SELECT c.tenant_id FROM {CLAIMS} AS c)"
_OWN: Final = f"tenant_id = {_TENANT}"
POLICIES: Final = (
    (_TENANTS, "SELECT", f"id = {_TENANT}", None),
    (_TENANTS, "UPDATE", f"id = {_TENANT}", f"id = {_TENANT}"),
    (TASKS, "SELECT", _OWN, None),
    (TASKS, "UPDATE", _OWN, _OWN),
    (STEPS, "SELECT", _OWN, None),
    (STEPS, "UPDATE", _OWN, _OWN),
    (EVENTS, "INSERT", None, _OWN),
)
GRANTS: Final = (
    (_TENANTS, "SELECT (id, status), UPDATE (status)"),
    (
        TASKS,
        "SELECT (id, tenant_id, status, agent_id, attempts), UPDATE (status, error_code, error_message, completed_at, claimed_by, claim_expires_at, updated_at)",
    ),
    (STEPS, "SELECT (id, tenant_id, task_id, status), UPDATE (status, completed_at)"),
    (EVENTS, "INSERT (tenant_id, task_id, type, agent_id, actor_id, data)"),
)
STOP_CODE: Final = "tenant_suspended"


def policy_name(table: str, command: str) -> str:
    return f"ad2_{table.rsplit('.', 1)[-1]}_{command.lower()}"


def _refuse(code: str, why: str) -> str:
    return f"RAISE EXCEPTION USING ERRCODE = '{code}', MESSAGE = 'ad2: {why}';"


_SET_SQL = f"""CREATE FUNCTION {SET_FN.split("(")[0]}(p_tenant uuid, p_status text, p_reason text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
  v_user uuid;
  v_tenant uuid;
  v_part text;
  v_claim jsonb;
  v_nonce uuid;
  v_old text;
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
     OR v_claim->>'status' IS DISTINCT FROM p_status
     OR v_claim->>'reason' IS DISTINCT FROM p_reason
     OR v_claim->>'nonce' IS NULL THEN
    {_refuse("42501", "no signed authorisation for this change")}
  END IF;
  v_nonce := (v_claim->>'nonce')::uuid;
  PERFORM 1 FROM {_USERS} WHERE id = v_user AND is_active AND is_platform_admin;
  IF NOT FOUND THEN
    {_refuse("42501", "not an active platform administrator")}
  END IF;
  IF p_status IS NULL OR p_status NOT IN ('active', 'suspended')
     OR p_reason IS NULL OR pg_catalog.btrim(p_reason) = '' OR pg_catalog.length(p_reason) > {MAX_REASON} THEN
    {_refuse("22023", "a status of active or suspended and a reason are required")}
  END IF;
  SELECT t.status INTO v_old FROM {_TENANTS} AS t WHERE t.id = p_tenant;
  IF NOT FOUND THEN
    {_refuse("22023", "unknown workspace")}
  END IF;
  UPDATE {_TENANTS} SET status = p_status WHERE id = p_tenant;
  IF p_status = 'suspended' THEN
    WITH ended AS (
      UPDATE {TASKS} SET status = 'failed', error_code = '{STOP_CODE}',
        error_message = 'stopped: this workspace was suspended by Nexoro staff',
        completed_at = pg_catalog.now(), claimed_by = NULL, claim_expires_at = NULL, updated_at = pg_catalog.now()
      WHERE tenant_id = p_tenant AND status = 'running' RETURNING id, agent_id, attempts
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
  VALUES (v_user, 'set_tenant_status', pg_catalog.jsonb_build_object('tenant_id', p_tenant, 'from', v_old, 'to', p_status, 'reason', p_reason, 'tasks_stopped', v_stopped), v_nonce);
END
$fn$"""

_SUSPENDED_SQL = f"""CREATE FUNCTION {SUSPENDED_FN} RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  RETURN EXISTS (SELECT 1 FROM {_TENANTS} AS t WHERE t.id = {_TENANT} AND t.status <> 'active');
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
        _s("set_tenant_status", _SET_SQL),
        _s("set_tenant_status: nobody by default", f"REVOKE ALL ON FUNCTION {SET_FN} FROM {_NOBODY}"),
        _s("set_tenant_status: the application role", f"GRANT EXECUTE ON FUNCTION {SET_FN} TO {APP_ROLE}"),
        _s("set_tenant_status: privileges (asserted)", acl_check(SET_FN, (APP_ROLE,), ADMIN_DEFINER_ROLE)),
    )  # fmt: skip
    out += _as(
        AUTH_DEFINER_ROLE,
        _s("tenant_suspended", _SUSPENDED_SQL),
        _s("tenant_suspended: nobody by default", f"REVOKE ALL ON FUNCTION {SUSPENDED_FN} FROM {_NOBODY}"),
        _s("tenant_suspended: the application role", f"GRANT EXECUTE ON FUNCTION {SUSPENDED_FN} TO {APP_ROLE}"),
        _s("tenant_suspended: privileges (asserted)", acl_check(SUSPENDED_FN, (APP_ROLE,), AUTH_DEFINER_ROLE)),
    )  # fmt: skip
    return out


def downgrade_statements() -> list[Statement]:
    out = _as(AUTH_DEFINER_ROLE, _s("drop tenant_suspended", f"DROP FUNCTION {SUSPENDED_FN}"))
    out += _as(ADMIN_DEFINER_ROLE, _s("drop set_tenant_status", f"DROP FUNCTION {SET_FN}"))
    out += _as(
        OWNER_ROLE,
        *[_s(f"revoke from the admin function: {table}", f"REVOKE {what} ON TABLE {table} FROM {ADMIN_DEFINER_ROLE}") for table, what in GRANTS],
        *[_s(f"drop admin policy on {table}", f"DROP POLICY {policy_name(table, c)} ON {table}") for table, c, _, _ in POLICIES],
    )  # fmt: skip
    return out


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
