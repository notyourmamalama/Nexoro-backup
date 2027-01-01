# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``pl2_0001``: the end of a grace period acts by itself, and staff can read plans (S8-T01).

* ``subscriptions.suspended_workspace``: true while the SUBSCRIPTION is what closed the workspace. A return to ``active``
  or ``trialing`` opens it only then, so a suspension made by staff by hand stays. Any change by hand clears it. Rows
  from before this revision start false: who closed those is unknown, so staff open them.
* ``subscriptions.grace_enforced_at``: when this overdue period was acted on; the timer acts once per period.
* ``nexoro_admin.end_grace()``: for the worker. No argument and no staff claim: it looks only at the client of the signed
  context and does nothing unless that client's grace has ended by the database's own clock. One ``audit_logs`` row.
* ``nexoro_admin.read_subscription(tenant)`` and ``nexoro_admin.list_plans()``: staff reads with the ``pl1_0001``
  checklist (signed context, one-use claim, active platform admin, one ``audit_logs`` row per read).
* ``set_subscription``, ``enforce_grace``, ``suspend_for_subscription`` (``pl1_0001``) and ``set_tenant_status``
  (``ad2_0001``) are replaced, same signatures. Everything that changes both rows locks the subscription first."""

from typing import Final

from app.admin import plan_sql, status_sql
from app.admin.entitlement_sql import TABLE as ENTITLEMENTS
from app.admin.plan_sql import (
    _DECLARE,
    NIL,
    PLANS,
    SUBSCRIPTIONS,
    SUSPEND_FN,
    _function,
    _guard,
)
from app.admin.tenant_sql import AUDIT
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import ADMIN_DEFINER_ROLE, OWNER_ROLE, SCHEMA_ADMIN
from app.db.principal_sql import _TENANTS, _as, _s
from app.db.tenant_sql import CLAIMS
from app.tasks.evidence_sql import REVISION as PREVIOUS_REVISION

REVISION: Final = "pl2_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION
END_FN: Final = f"{SCHEMA_ADMIN}.end_grace()"
READ_FN: Final = f"{SCHEMA_ADMIN}.read_subscription(uuid)"
LIST_FN: Final = f"{SCHEMA_ADMIN}.list_plans()"
_SUSPEND = SUSPEND_FN.split("(")[0]
_OVERDUE = "s.state = 'past_due' AND s.grace_until <= pg_catalog.now()"


def _changed(sql: str, *parts: tuple[str, str]) -> str:
    """An earlier function with exact parts replaced (asserted, so a changed original fails loudly)."""
    for old, new in (("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION"), *parts):
        if sql.count(old) != 1:
            raise ValueError(f"pl2: the function no longer contains exactly one of: {old[:40]}")
        sql = sql.replace(old, new, 1)
    return sql


_OPENS = f"UPDATE {_TENANTS} SET status = 'active' WHERE id = p_tenant;"
NEW: Final = {
    "suspend_for_subscription": _changed(
        plan_sql._SUSPEND_SQL,
        (
            f"UPDATE {_TENANTS} SET status = 'suspended' WHERE id = p_tenant;",
            f"""UPDATE {_TENANTS} SET status = 'suspended' WHERE id = p_tenant AND status <> 'suspended';
  IF FOUND THEN
    UPDATE {SUBSCRIPTIONS} SET suspended_workspace = true WHERE tenant_id = p_tenant;
  END IF;""",
        ),
    ),
    "set_subscription": _changed(
        plan_sql._SET_SUB_SQL,
        (
            "    changed_by = v_user, changed_at = pg_catalog.now();",
            f"""    grace_enforced_at = CASE WHEN p_state = 'past_due' AND {SUBSCRIPTIONS}.state = 'past_due' THEN {SUBSCRIPTIONS}.grace_enforced_at END,
    changed_by = v_user, changed_at = pg_catalog.now();""",
        ),
        (
            f"""ELSIF v_old_state IN ('canceled', 'past_due') AND p_state IN ('active', 'trialing') THEN
    {_OPENS}""",
            f"""ELSIF p_state IN ('active', 'trialing') THEN
    UPDATE {SUBSCRIPTIONS} SET suspended_workspace = false WHERE tenant_id = p_tenant AND suspended_workspace;
    IF FOUND THEN
      {_OPENS}
    END IF;""",
        ),
    ),
    "enforce_grace": _changed(
        plan_sql._GRACE_SQL,
        (
            f"""SELECT true INTO v_due FROM {SUBSCRIPTIONS} AS s
  WHERE s.tenant_id = p_tenant AND {_OVERDUE};""",
            f"""UPDATE {SUBSCRIPTIONS} AS s SET grace_enforced_at = pg_catalog.now()
  WHERE s.tenant_id = p_tenant AND {_OVERDUE} RETURNING true INTO v_due;""",
        ),
    ),
    "set_tenant_status": _changed(
        status_sql._SET_SQL,
        (
            f"  UPDATE {_TENANTS} SET status = p_status WHERE id = p_tenant;",
            f"""  UPDATE {SUBSCRIPTIONS} SET suspended_workspace = false WHERE tenant_id = p_tenant AND suspended_workspace;
  UPDATE {_TENANTS} SET status = p_status WHERE id = p_tenant;""",
        ),
    ),
}
OLD: Final = {
    name: sql.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)
    for name, sql in (
        ("suspend_for_subscription", plan_sql._SUSPEND_SQL),
        ("set_subscription", plan_sql._SET_SUB_SQL),
        ("enforce_grace", plan_sql._GRACE_SQL),
        ("set_tenant_status", status_sql._SET_SQL),
    )
}

_END_SQL = f"""CREATE FUNCTION {END_FN.replace("()", "")}() RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
  v_user uuid;
  v_tenant uuid;
  v_stopped integer;
BEGIN
  SELECT c.user_id, c.tenant_id INTO v_user, v_tenant FROM {CLAIMS} AS c;
  IF NOT FOUND THEN
    RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'pl2: no signed context';
  END IF;
  UPDATE {SUBSCRIPTIONS} AS s SET grace_enforced_at = pg_catalog.now()
  WHERE s.tenant_id = v_tenant AND {_OVERDUE} AND s.grace_enforced_at IS NULL;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  v_stopped := {_SUSPEND}(v_tenant, v_user);
  INSERT INTO {AUDIT} (admin_user_id, function, detail, nonce)
  VALUES (v_user, 'end_grace', pg_catalog.jsonb_build_object('tenant_id', v_tenant, 'automatic', true, 'tasks_stopped', v_stopped), pg_catalog.gen_random_uuid());
  RETURN true;
END
$fn$"""

_READ_SQL = f"""CREATE FUNCTION {READ_FN.split("(")[0]}(p_tenant uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
{_DECLARE}
  v_out jsonb;
BEGIN
  {
    _guard(
        "platform_read_subscription",
        "v_tenant IS DISTINCT FROM p_tenant",
        '''
     OR v_claim->>'tenant' IS DISTINCT FROM p_tenant::text''',
    )
}
  SELECT pg_catalog.jsonb_build_object(
    'workspace', t.status,
    'subscription', (SELECT pg_catalog.jsonb_build_object('plan', s.plan_code, 'state', s.state, 'grace_days', s.grace_days,
        'grace_until', s.grace_until, 'suspended_workspace', s.suspended_workspace)
      FROM {SUBSCRIPTIONS} AS s WHERE s.tenant_id = p_tenant),
    'limits', (SELECT pg_catalog.jsonb_build_object('mailboxes_enabled', e.mailboxes_enabled, 'max_agents', e.max_agents,
        'max_desktops', e.max_desktops, 'max_concurrent_tasks', e.max_concurrent_tasks)
      FROM {ENTITLEMENTS} AS e WHERE e.tenant_id = p_tenant)
  ) INTO v_out FROM {_TENANTS} AS t WHERE t.id = p_tenant;
  IF v_out IS NULL THEN
    RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'pl2: no such workspace';
  END IF;
  INSERT INTO {AUDIT} (admin_user_id, function, detail, nonce)
  VALUES (v_user, 'read_subscription', pg_catalog.jsonb_build_object('tenant_id', p_tenant), v_nonce);
  RETURN v_out;
END
$fn$"""

_LIST_SQL = f"""CREATE FUNCTION {LIST_FN.replace("()", "")}() RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
{_DECLARE}
  v_out jsonb;
BEGIN
  {_guard("platform_list_plans", f"v_tenant IS DISTINCT FROM '{NIL}'::uuid", "")}
  SELECT COALESCE(pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object('code', p.code, 'name', p.name, 'mailboxes_enabled', p.mailboxes_enabled,
      'max_agents', p.max_agents, 'max_desktops', p.max_desktops, 'max_concurrent_tasks', p.max_concurrent_tasks, 'active', p.active) ORDER BY p.code), '[]'::jsonb)
  INTO v_out FROM {PLANS} AS p;
  INSERT INTO {AUDIT} (admin_user_id, function, detail, nonce)
  VALUES (v_user, 'list_plans', pg_catalog.jsonb_build_object('plans', pg_catalog.jsonb_array_length(v_out)), v_nonce);
  RETURN v_out;
END
$fn$"""

_DOWNGRADE_GUARD = f"""DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM {SUBSCRIPTIONS} WHERE suspended_workspace OR grace_enforced_at IS NOT NULL) THEN
    RAISE EXCEPTION 'pl2 rollback refused: a subscription has closed a workspace or ended a grace period';
  END IF;
END
$do$"""


def upgrade_statements() -> list[Statement]:
    out = _as(
        OWNER_ROLE,
        _s("subscriptions: who closed the workspace, and when the grace was enforced", f"ALTER TABLE {SUBSCRIPTIONS} ADD COLUMN suspended_workspace boolean NOT NULL DEFAULT false, ADD COLUMN grace_enforced_at timestamptz"),
        _s("subscriptions: the staff function reads and writes them", f"GRANT SELECT (suspended_workspace, grace_enforced_at), UPDATE (suspended_workspace, grace_enforced_at) ON TABLE {SUBSCRIPTIONS} TO {ADMIN_DEFINER_ROLE}"),
    )  # fmt: skip
    out += _as(
        ADMIN_DEFINER_ROLE,
        *(_s(f"{name}: replaced", sql) for name, sql in NEW.items()),
        *_function(END_FN, "end_grace", _END_SQL),
        *_function(READ_FN, "read_subscription", _READ_SQL),
        *_function(LIST_FN, "list_plans", _LIST_SQL),
    )
    return out


def downgrade_statements() -> list[Statement]:
    """Refuses while it would forget who closed a workspace. Forced RLS hides rows from the owner, so it is
    lifted for the look only and restored in the same transaction."""
    out = _as(
        OWNER_ROLE,
        _s("look without forced RLS", f"ALTER TABLE {SUBSCRIPTIONS} NO FORCE ROW LEVEL SECURITY"),
        _s("refuse while the subscription holds a workspace closed", _DOWNGRADE_GUARD),
        _s("force RLS again", f"ALTER TABLE {SUBSCRIPTIONS} FORCE ROW LEVEL SECURITY"),
    )
    out += _as(
        ADMIN_DEFINER_ROLE,
        *(_s(f"drop {fn}", f"DROP FUNCTION {fn}") for fn in (LIST_FN, READ_FN, END_FN)),
        *(_s(f"{name}: as before", sql) for name, sql in OLD.items()),
    )
    out += _as(
        OWNER_ROLE,
        _s(
            "drop the two columns",
            f"ALTER TABLE {SUBSCRIPTIONS} DROP COLUMN suspended_workspace, DROP COLUMN grace_enforced_at",
        ),
    )
    return out


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
