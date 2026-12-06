# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``ad4_0001``: platform staff stop and resume ALL execution (S5-T11, slice 3: global stop).

* ``nexoro.platform_controls``: ONE row (``id`` is always true) holding ``execution_stopped`` and who/when/why. The
  application role has no access to the table; forced RLS gives only the staff function's role a policy.
* ``nexoro_admin.set_execution_stop(stopped, reason)``: the checklist of ``ad1``-``ad3``. The signed context must name
  an ACTIVE PLATFORM ADMIN (read from ``users``) and carry the NIL workspace id (a global change belongs to no
  workspace); its ``admin`` claim must be version 1, purpose ``platform_set_execution_stop`` and name exactly these
  arguments (the reason included) plus a one-use nonce. A non-empty reason is required. One ``audit_logs`` row (from,
  to, reason) is written in the same transaction.
* ``nexoro_admin.execution_stopped()``: a boolean any workspace's context may read (the workers' question).
  Claims and lease renewals refuse while it is true.
* ``nexoro_admin.lease_stopped(expires_at)``: true when a lease ran out DURING a stop, that is, at or after the stop began
  and (the stop is still on, or at or before the resume). Such a lease lapsed because renewals were refused, so its expiry
  is FINAL and carries the code ``execution_stopped`` (never a retry, never ``lease_expired``), even if the stop was lifted
  before the lapse was settled. A lease that ran out before the stop, or after the resume, is an ordinary lapse.

Design note: unlike the tenant and agent stops, this function does NOT end running tasks itself. Every workspace's own
context still works, so each task's worker writes the outcome at its next safe boundary through the ordinary fenced
write, and a task whose worker is gone is settled by lease expiry. That keeps the staff function's row access limited
to its own signed workspace (a function that ended tasks of every workspace would need a policy over all of them).

Refusals: ``42501`` not authorised, ``22023`` bad argument."""

from typing import Final

from app.admin.agent_stop_sql import REVISION as PREVIOUS_REVISION
from app.admin.tenant_sql import AUDIT
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import ADMIN_DEFINER_ROLE, APP_ROLE, OWNER_ROLE, SCHEMA_ADMIN, SCHEMA_APP
from app.db.principal_sql import _NOBODY, _USERS, _as, _s
from app.db.tenant_sql import CLAIMS, acl_check

REVISION: Final = "ad4_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

PURPOSE: Final = "platform_set_execution_stop"
VERSION: Final = 1
MAX_REASON: Final = 500
STOP_CODE: Final = "execution_stopped"
NIL: Final = "00000000-0000-0000-0000-000000000000"
CONTROLS: Final = f"{SCHEMA_APP}.platform_controls"
SET_FN: Final = f"{SCHEMA_ADMIN}.set_execution_stop(boolean, text)"
STOPPED_FN: Final = f"{SCHEMA_ADMIN}.execution_stopped()"
LEASE_FN: Final = f"{SCHEMA_ADMIN}.lease_stopped(timestamptz)"


def _refuse(code: str, why: str) -> str:
    return f"RAISE EXCEPTION USING ERRCODE = '{code}', MESSAGE = 'ad4: {why}';"


_SET_SQL = f"""CREATE FUNCTION {SET_FN.split("(")[0]}(p_stopped boolean, p_reason text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
  v_user uuid;
  v_tenant uuid;
  v_part text;
  v_claim jsonb;
  v_nonce uuid;
  v_old boolean;
BEGIN
  SELECT c.user_id, c.tenant_id INTO v_user, v_tenant FROM {CLAIMS} AS c;
  IF NOT FOUND OR v_tenant IS DISTINCT FROM '{NIL}'::uuid THEN
    {_refuse("42501", "no signed global context")}
  END IF;
  v_part := pg_catalog.translate(pg_catalog.split_part(pg_catalog.current_setting('app.ctx', true), '.', 2), '-_', '+/');
  v_claim := pg_catalog.convert_from(pg_catalog.decode(
    pg_catalog.rpad(v_part, (pg_catalog.length(v_part) + 3) / 4 * 4, '='), 'base64'), 'UTF8')::jsonb->'admin';
  IF v_claim IS NULL OR pg_catalog.jsonb_typeof(v_claim) <> 'object'
     OR v_claim->'v' IS DISTINCT FROM pg_catalog.to_jsonb({VERSION})
     OR v_claim->>'purpose' IS DISTINCT FROM '{PURPOSE}'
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
  IF p_stopped IS NULL OR p_reason IS NULL OR pg_catalog.btrim(p_reason) = '' OR pg_catalog.length(p_reason) > {MAX_REASON} THEN
    {_refuse("22023", "stopped or not, and a reason, are required")}
  END IF;
  SELECT execution_stopped INTO v_old FROM {CONTROLS} WHERE id;
  IF NOT FOUND THEN
    {_refuse("22023", "platform controls are missing")}
  END IF;
  UPDATE {CONTROLS} SET execution_stopped = p_stopped, reason = p_reason, changed_by = v_user, changed_at = pg_catalog.now(),
    stopped_at = CASE WHEN p_stopped AND NOT v_old THEN pg_catalog.now() ELSE stopped_at END,
    resumed_at = CASE WHEN NOT p_stopped AND v_old THEN pg_catalog.now() ELSE resumed_at END
  WHERE id;
  INSERT INTO {AUDIT} (admin_user_id, function, detail, nonce)
  VALUES (v_user, 'set_execution_stop', pg_catalog.jsonb_build_object('from', v_old, 'to', p_stopped, 'reason', p_reason), v_nonce);
END
$fn$"""

_STOPPED_SQL = f"""CREATE FUNCTION {STOPPED_FN} RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  RETURN COALESCE((SELECT c.execution_stopped FROM {CONTROLS} AS c WHERE c.id), false);
END
$fn$"""

_LEASE_SQL = f"""CREATE FUNCTION {LEASE_FN.replace("(timestamptz)", "")}(p_expires timestamptz) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  RETURN COALESCE((SELECT c.stopped_at <= p_expires AND (c.execution_stopped OR p_expires <= c.resumed_at)
                   FROM {CONTROLS} AS c WHERE c.id), false);
END
$fn$"""


def upgrade_statements() -> list[Statement]:
    out = _as(
        OWNER_ROLE,
        _s(
            "platform controls (one row)",
            f"CREATE TABLE {CONTROLS} (\n"
            "  id boolean PRIMARY KEY DEFAULT true CONSTRAINT platform_controls_single CHECK (id),\n"
            "  execution_stopped boolean NOT NULL DEFAULT false,\n"
            "  reason text,\n"
            "  changed_by uuid,\n"
            "  changed_at timestamptz,\n"
            "  stopped_at timestamptz,\n"
            "  resumed_at timestamptz\n"
            ")",
        ),
        _s("platform controls: the one row", f"INSERT INTO {CONTROLS} (id) VALUES (true)"),
        _s("platform controls: enable RLS", f"ALTER TABLE {CONTROLS} ENABLE ROW LEVEL SECURITY"),
        _s("platform controls: force RLS", f"ALTER TABLE {CONTROLS} FORCE ROW LEVEL SECURITY"),
        _s("platform controls: nobody by default", f"REVOKE ALL ON TABLE {CONTROLS} FROM {_NOBODY}, {APP_ROLE}"),
        _s("platform controls: staff function reads", f"CREATE POLICY ad4_platform_controls_select ON {CONTROLS} AS PERMISSIVE FOR SELECT TO {ADMIN_DEFINER_ROLE} USING (true)"),
        _s("platform controls: staff function changes", f"CREATE POLICY ad4_platform_controls_update ON {CONTROLS} AS PERMISSIVE FOR UPDATE TO {ADMIN_DEFINER_ROLE} USING (true) WITH CHECK (true)"),
        _s("platform controls: grants", f"GRANT SELECT, UPDATE (execution_stopped, reason, changed_by, changed_at, stopped_at, resumed_at) ON TABLE {CONTROLS} TO {ADMIN_DEFINER_ROLE}"),
    )  # fmt: skip
    out += _as(
        ADMIN_DEFINER_ROLE,
        _s("set_execution_stop", _SET_SQL),
        _s("set_execution_stop: nobody by default", f"REVOKE ALL ON FUNCTION {SET_FN} FROM {_NOBODY}"),
        _s("set_execution_stop: the application role", f"GRANT EXECUTE ON FUNCTION {SET_FN} TO {APP_ROLE}"),
        _s("set_execution_stop: privileges (asserted)", acl_check(SET_FN, (APP_ROLE,), ADMIN_DEFINER_ROLE)),
        _s("execution_stopped", _STOPPED_SQL),
        _s("execution_stopped: nobody by default", f"REVOKE ALL ON FUNCTION {STOPPED_FN} FROM {_NOBODY}"),
        _s("execution_stopped: the application role", f"GRANT EXECUTE ON FUNCTION {STOPPED_FN} TO {APP_ROLE}"),
        _s("execution_stopped: privileges (asserted)", acl_check(STOPPED_FN, (APP_ROLE,), ADMIN_DEFINER_ROLE)),
        _s("lease_stopped", _LEASE_SQL),
        _s("lease_stopped: nobody by default", f"REVOKE ALL ON FUNCTION {LEASE_FN} FROM {_NOBODY}"),
        _s("lease_stopped: the application role", f"GRANT EXECUTE ON FUNCTION {LEASE_FN} TO {APP_ROLE}"),
        _s("lease_stopped: privileges (asserted)", acl_check(LEASE_FN, (APP_ROLE,), ADMIN_DEFINER_ROLE)),
    )  # fmt: skip
    return out


def downgrade_statements() -> list[Statement]:
    out = _as(
        ADMIN_DEFINER_ROLE,
        _s("drop lease_stopped", f"DROP FUNCTION {LEASE_FN}"),
        _s("drop execution_stopped", f"DROP FUNCTION {STOPPED_FN}"),
        _s("drop set_execution_stop", f"DROP FUNCTION {SET_FN}"),
    )
    out += _as(
        OWNER_ROLE,
        _s("drop the platform controls (policies and grants go with it)", f"DROP TABLE {CONTROLS}"),
    )
    return out


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
