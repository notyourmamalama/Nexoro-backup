# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``pl1_0001``: plans and subscriptions (S8-T01). Reviewed offline only; NOT applied.

* ``nexoro.plans``: the catalog (code, name, ``mailboxes_enabled``, ``max_agents``, ``max_desktops``, ``active``), written
  by staff for the whole platform (a context naming the NIL workspace, as ``ad4_0001`` does). No prices, no provider ids.
* ``nexoro.subscriptions``: one row per client: plan, state (``trialing``, ``active``, ``past_due``, ``canceled``), the
  grace days and the moment the grace ends. A client's own context may only READ its row.
* ``nexoro.tenant_entitlements.max_desktops`` and ``max_concurrent_tasks``: two more limits, copied from the plan like
  the others (S8-T03 amended this revision: it was applied nowhere but throwaway databases).
* ``nexoro_admin.set_plan(...)``: create or change a plan. Changing a plan does NOT change clients already on it.
* ``nexoro_admin.set_subscription(tenant, plan, state, grace_days)``: sets the subscription, COPIES the plan's limits into
  ``tenant_entitlements`` (so the existing enforcement keeps working), and lets the state drive the workspace: ``canceled``
  suspends it and ends its running tasks (the ``ad2_0001`` effects, code ``tenant_suspended``); a return to ``active`` or
  ``trialing`` from ``canceled`` or ``past_due`` resumes it; ``past_due`` records when the grace ends.
* ``nexoro_admin.enforce_grace(tenant)``: suspends a client whose ``past_due`` grace has ended. Nothing runs it on a timer yet.

Every function: signed context, a one-use ``admin`` claim naming exactly its arguments, an ACTIVE platform admin, one
``audit_logs`` row. Refusals: ``42501`` not authorised, ``22023`` invalid details."""

from typing import Final

from app.admin.entitlement_sql import TABLE as ENTITLEMENTS
from app.admin.tenant_sql import AUDIT
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import (
    ADMIN_DEFINER_ROLE,
    APP_ROLE,
    OWNER_ROLE,
    SCHEMA_ADMIN,
    SCHEMA_APP,
    SCHEMA_SEC,
    SEC_OWNER_ROLE,
)
from app.db.principal_sql import _NOBODY, _TENANTS, _USERS, _as, _s
from app.db.tenant_sql import CLAIMS, acl_check
from app.sandbox.desktop_sql import REVISION as PREVIOUS_REVISION
from app.skills.sql import _policy as _app_policy
from app.skills.sql import _protect
from app.tasks.sql import EVENTS, STEPS, TASKS

REVISION: Final = "pl1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION
VERSION: Final = 1
NIL: Final = "00000000-0000-0000-0000-000000000000"
MAX_LIMIT: Final = 1_000_000
STATES: Final = ("trialing", "active", "past_due", "canceled")
PLANS: Final = f"{SCHEMA_APP}.plans"
SUBSCRIPTIONS: Final = f"{SCHEMA_APP}.subscriptions"
PLAN_PURPOSE: Final = "platform_set_plan"
SUBSCRIPTION_PURPOSE: Final = "platform_set_subscription"
GRACE_PURPOSE: Final = "platform_enforce_grace"
SET_PLAN_FN: Final = (
    f"{SCHEMA_ADMIN}.set_plan(text, text, boolean, integer, integer, integer, boolean)"
)
SET_SUB_FN: Final = f"{SCHEMA_ADMIN}.set_subscription(uuid, text, text, integer)"
GRACE_FN: Final = f"{SCHEMA_ADMIN}.enforce_grace(uuid)"
SUSPEND_FN: Final = f"{SCHEMA_ADMIN}.suspend_for_subscription(uuid, uuid)"
_TENANT: Final = f"(SELECT c.tenant_id FROM {CLAIMS} AS c)"
_CODE = "'^[a-z][a-z0-9_-]{0,49}$'"


def _refuse(code: str, why: str) -> str:
    return f"RAISE EXCEPTION USING ERRCODE = '{code}', MESSAGE = 'pl1: {why}';"


def _guard(purpose: str, scope: str, checks: str) -> str:
    """The shared opening of every function: the signed context (``scope`` is the workspace check), the one-use claim
    naming exactly the arguments (``checks``), and an active platform administrator. Sets v_user and v_nonce."""
    return f"""SELECT c.user_id, c.tenant_id INTO v_user, v_tenant FROM {CLAIMS} AS c;
  IF NOT FOUND OR {scope} THEN
    {_refuse("42501", "no signed context for this scope")}
  END IF;
  v_part := pg_catalog.translate(pg_catalog.split_part(pg_catalog.current_setting('app.ctx', true), '.', 2), '-_', '+/');
  v_claim := pg_catalog.convert_from(pg_catalog.decode(
    pg_catalog.rpad(v_part, (pg_catalog.length(v_part) + 3) / 4 * 4, '='), 'base64'), 'UTF8')::jsonb->'admin';
  IF v_claim IS NULL OR pg_catalog.jsonb_typeof(v_claim) <> 'object'
     OR v_claim->'v' IS DISTINCT FROM pg_catalog.to_jsonb({VERSION})
     OR v_claim->>'purpose' IS DISTINCT FROM '{purpose}'{checks}
     OR v_claim->>'nonce' IS NULL THEN
    {_refuse("42501", "no signed authorisation for this change")}
  END IF;
  v_nonce := (v_claim->>'nonce')::uuid;
  PERFORM 1 FROM {_USERS} WHERE id = v_user AND is_active AND is_platform_admin;
  IF NOT FOUND THEN
    {_refuse("42501", "not an active platform administrator")}
  END IF;"""


_DECLARE = """DECLARE
  v_user uuid;
  v_tenant uuid;
  v_part text;
  v_claim jsonb;
  v_nonce uuid;"""

_SET_PLAN_SQL = f"""CREATE FUNCTION {
    SET_PLAN_FN.split("(")[0]
}(p_code text, p_name text, p_mailboxes boolean, p_max_agents integer, p_max_desktops integer, p_max_concurrent integer, p_active boolean) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
{_DECLARE}
  v_old jsonb;
BEGIN
  {
    _guard(
        PLAN_PURPOSE,
        f"v_tenant IS DISTINCT FROM '{NIL}'::uuid",
        '''
     OR v_claim->>'code' IS DISTINCT FROM p_code
     OR v_claim->>'name' IS DISTINCT FROM p_name
     OR v_claim->'mailboxes' IS DISTINCT FROM pg_catalog.to_jsonb(p_mailboxes)
     OR v_claim->'max_agents' IS DISTINCT FROM pg_catalog.to_jsonb(p_max_agents)
     OR v_claim->'max_desktops' IS DISTINCT FROM pg_catalog.to_jsonb(p_max_desktops)
     OR v_claim->'max_concurrent_tasks' IS DISTINCT FROM pg_catalog.to_jsonb(p_max_concurrent)
     OR v_claim->'active' IS DISTINCT FROM pg_catalog.to_jsonb(p_active)''',
    )
}
  IF p_code IS NULL OR p_code !~ {
    _CODE
} OR p_name IS NULL OR pg_catalog.btrim(p_name) = '' OR pg_catalog.length(p_name) > 100
     OR p_mailboxes IS NULL OR p_active IS NULL
     OR (p_max_agents IS NOT NULL AND (p_max_agents < 0 OR p_max_agents > {MAX_LIMIT}))
     OR (p_max_desktops IS NOT NULL AND (p_max_desktops < 0 OR p_max_desktops > {MAX_LIMIT}))
     OR (p_max_concurrent IS NOT NULL AND (p_max_concurrent < 1 OR p_max_concurrent > {
    MAX_LIMIT
})) THEN
    {_refuse("22023", "invalid plan")}
  END IF;
  SELECT pg_catalog.to_jsonb(p) - 'updated_by' - 'updated_at' INTO v_old FROM {
    PLANS
} AS p WHERE p.code = p_code;
  INSERT INTO {
    PLANS
} (code, name, mailboxes_enabled, max_agents, max_desktops, max_concurrent_tasks, active, updated_by)
  VALUES (p_code, p_name, p_mailboxes, p_max_agents, p_max_desktops, p_max_concurrent, p_active, v_user)
  ON CONFLICT (code) DO UPDATE SET name = p_name, mailboxes_enabled = p_mailboxes, max_agents = p_max_agents,
    max_desktops = p_max_desktops, max_concurrent_tasks = p_max_concurrent, active = p_active, updated_by = v_user, updated_at = pg_catalog.now();
  INSERT INTO {AUDIT} (admin_user_id, function, detail, nonce)
  VALUES (v_user, 'set_plan', pg_catalog.jsonb_build_object('code', p_code, 'from', v_old, 'name', p_name, 'mailboxes', p_mailboxes, 'max_agents', p_max_agents, 'max_desktops', p_max_desktops, 'max_concurrent_tasks', p_max_concurrent, 'active', p_active), v_nonce);
END
$fn$"""

# internal: not executable by the application role; called only by the functions below (same owner)
_SUSPEND_SQL = f"""CREATE FUNCTION {SUSPEND_FN.split("(")[0]}(p_tenant uuid, p_actor uuid) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
  v_stopped integer := 0;
BEGIN
  UPDATE {_TENANTS} SET status = 'suspended' WHERE id = p_tenant;
  WITH ended AS (
    UPDATE {TASKS} SET status = 'failed', error_code = 'tenant_suspended',
      error_message = 'stopped: this workspace was suspended because its subscription ended',
      completed_at = pg_catalog.now(), claimed_by = NULL, claim_expires_at = NULL, updated_at = pg_catalog.now()
    WHERE tenant_id = p_tenant AND status = 'running' RETURNING id, agent_id, attempts
  ), closed AS (
    UPDATE {STEPS} SET status = 'cancelled', completed_at = pg_catalog.now()
    WHERE tenant_id = p_tenant AND status IN ('pending', 'running') AND task_id IN (SELECT e.id FROM ended AS e)
    RETURNING 1
  ), logged AS (
    INSERT INTO {EVENTS} (tenant_id, task_id, type, agent_id, actor_id, data)
    SELECT p_tenant, e.id, 'task.failed', e.agent_id, p_actor,
           pg_catalog.jsonb_build_object('attempt', e.attempts::text, 'error_code', 'tenant_suspended')
    FROM ended AS e RETURNING 1
  )
  SELECT pg_catalog.count(*) INTO v_stopped FROM ended;
  RETURN v_stopped;
END
$fn$"""

_SET_SUB_SQL = f"""CREATE FUNCTION {
    SET_SUB_FN.split("(")[0]
}(p_tenant uuid, p_plan text, p_state text, p_grace_days integer) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
{_DECLARE}
  v_old_state text;
  v_old_plan text;
  v_mailboxes boolean;
  v_agents integer;
  v_desktops integer;
  v_concurrent integer;
  v_stopped integer := 0;
BEGIN
  {
    _guard(
        SUBSCRIPTION_PURPOSE,
        "v_tenant IS DISTINCT FROM p_tenant",
        '''
     OR v_claim->>'tenant' IS DISTINCT FROM p_tenant::text
     OR v_claim->>'plan' IS DISTINCT FROM p_plan
     OR v_claim->>'state' IS DISTINCT FROM p_state
     OR v_claim->'grace_days' IS DISTINCT FROM pg_catalog.to_jsonb(p_grace_days)''',
    )
}
  IF p_state IS NULL OR p_state NOT IN ({", ".join(repr(s) for s in STATES)}) OR p_plan IS NULL
     OR p_grace_days IS NULL OR p_grace_days < 0 OR p_grace_days > 90 THEN
    {_refuse("22023", "invalid subscription")}
  END IF;
  PERFORM 1 FROM {_TENANTS} AS t WHERE t.id = p_tenant;
  IF NOT FOUND THEN
    {_refuse("22023", "no such workspace")}
  END IF;
  SELECT p.mailboxes_enabled, p.max_agents, p.max_desktops, p.max_concurrent_tasks INTO v_mailboxes, v_agents, v_desktops, v_concurrent
  FROM {PLANS} AS p WHERE p.code = p_plan AND p.active;
  IF NOT FOUND THEN
    {_refuse("22023", "no such active plan")}
  END IF;
  SELECT s.state, s.plan_code INTO v_old_state, v_old_plan FROM {
    SUBSCRIPTIONS
} AS s WHERE s.tenant_id = p_tenant;
  INSERT INTO {SUBSCRIPTIONS} (tenant_id, plan_code, state, grace_days, grace_until, changed_by)
  VALUES (p_tenant, p_plan, p_state, p_grace_days,
          CASE WHEN p_state = 'past_due' THEN pg_catalog.now() + pg_catalog.make_interval(days => p_grace_days) END, v_user)
  ON CONFLICT (tenant_id) DO UPDATE SET plan_code = p_plan, state = p_state, grace_days = p_grace_days,
    grace_until = CASE WHEN p_state <> 'past_due' THEN NULL
                       WHEN {SUBSCRIPTIONS}.state = 'past_due' THEN {SUBSCRIPTIONS}.grace_until
                       ELSE pg_catalog.now() + pg_catalog.make_interval(days => p_grace_days) END,
    changed_by = v_user, changed_at = pg_catalog.now();
  INSERT INTO {
    ENTITLEMENTS
} (tenant_id, mailboxes_enabled, max_agents, max_desktops, max_concurrent_tasks, updated_by)
  VALUES (p_tenant, v_mailboxes, v_agents, v_desktops, v_concurrent, v_user)
  ON CONFLICT (tenant_id) DO UPDATE SET mailboxes_enabled = v_mailboxes, max_agents = v_agents,
    max_desktops = v_desktops, max_concurrent_tasks = v_concurrent, updated_by = v_user, updated_at = pg_catalog.now();
  IF p_state = 'canceled' THEN
    v_stopped := {SUSPEND_FN.split("(")[0]}(p_tenant, v_user);
  ELSIF v_old_state IN ('canceled', 'past_due') AND p_state IN ('active', 'trialing') THEN
    UPDATE {_TENANTS} SET status = 'active' WHERE id = p_tenant;
  END IF;
  INSERT INTO {AUDIT} (admin_user_id, function, detail, nonce)
  VALUES (v_user, 'set_subscription', pg_catalog.jsonb_build_object('tenant_id', p_tenant, 'plan_from', v_old_plan, 'plan_to', p_plan, 'state_from', v_old_state, 'state_to', p_state, 'grace_days', p_grace_days, 'tasks_stopped', v_stopped), v_nonce);
END
$fn$"""

_GRACE_SQL = f"""CREATE FUNCTION {GRACE_FN.split("(")[0]}(p_tenant uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
{_DECLARE}
  v_stopped integer := 0;
  v_due boolean;
BEGIN
  {
    _guard(
        GRACE_PURPOSE,
        "v_tenant IS DISTINCT FROM p_tenant",
        '''
     OR v_claim->>'tenant' IS DISTINCT FROM p_tenant::text''',
    )
}
  SELECT true INTO v_due FROM {SUBSCRIPTIONS} AS s
  WHERE s.tenant_id = p_tenant AND s.state = 'past_due' AND s.grace_until <= pg_catalog.now();
  IF v_due IS NOT TRUE THEN
    RETURN false;
  END IF;
  v_stopped := {SUSPEND_FN.split("(")[0]}(p_tenant, v_user);
  INSERT INTO {AUDIT} (admin_user_id, function, detail, nonce)
  VALUES (v_user, 'enforce_grace', pg_catalog.jsonb_build_object('tenant_id', p_tenant, 'tasks_stopped', v_stopped), v_nonce);
  RETURN true;
END
$fn$"""

_NO_APP_WRITE = f"""DO $do$
BEGIN
  IF pg_catalog.has_any_column_privilege('{APP_ROLE}', '{SUBSCRIPTIONS}', 'INSERT')
     OR pg_catalog.has_any_column_privilege('{APP_ROLE}', '{SUBSCRIPTIONS}', 'UPDATE')
     OR pg_catalog.has_table_privilege('{APP_ROLE}', '{SUBSCRIPTIONS}', 'DELETE')
     OR pg_catalog.has_table_privilege('{APP_ROLE}', '{PLANS}', 'SELECT') THEN
    RAISE EXCEPTION 'pl1: the application role must only read its own subscription';
  END IF;
END
$do$"""

_DOWNGRADE_GUARD = f"""DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM {SUBSCRIPTIONS}) OR EXISTS (SELECT 1 FROM {PLANS}) THEN
    RAISE EXCEPTION 'pl1 downgrade refused: plans or subscriptions exist';
  END IF;
END
$do$"""


def _admin_policy(
    table: str, name: str, command: str, using: str | None, check: str | None
) -> Statement:
    clauses = (f" USING ({using})" if using else "") + (f" WITH CHECK ({check})" if check else "")
    return _s(
        f"admin policy: {command.lower()} on {table}",
        f"CREATE POLICY {name} ON {table} AS PERMISSIVE FOR {command} TO {ADMIN_DEFINER_ROLE}{clauses}",
    )


def _function(fn: str, label: str, sql: str, *, app: bool = True) -> list[Statement]:
    out = [
        _s(label, sql),
        _s(f"{label}: nobody by default", f"REVOKE ALL ON FUNCTION {fn} FROM {_NOBODY}"),
    ]
    if app:
        out.append(
            _s(f"{label}: the application role", f"GRANT EXECUTE ON FUNCTION {fn} TO {APP_ROLE}")
        )
    out.append(
        _s(
            f"{label}: privileges (asserted)",
            acl_check(fn, (APP_ROLE,) if app else (), ADMIN_DEFINER_ROLE),
        )
    )
    return out


def upgrade_statements() -> list[Statement]:
    out = _as(
        SEC_OWNER_ROLE,
        _s("temporary: owner may reference the claims (schema)", f"GRANT USAGE ON SCHEMA {SCHEMA_SEC} TO {OWNER_ROLE}"),
        _s("temporary: owner may reference the claims (function)", f"GRANT EXECUTE ON FUNCTION {CLAIMS} TO {OWNER_ROLE}"),
    )  # fmt: skip
    out += _as(
        OWNER_ROLE,
        _s(
            "plans (the platform catalog)",
            f"CREATE TABLE {PLANS} (\n"
            f"  code text PRIMARY KEY CONSTRAINT plans_code_check CHECK (code ~ {_CODE}),\n"
            "  name text NOT NULL CONSTRAINT plans_name_check CHECK (pg_catalog.btrim(name) <> '' AND pg_catalog.length(name) <= 100),\n"
            "  mailboxes_enabled boolean NOT NULL,\n"
            f"  max_agents integer CONSTRAINT plans_agents_check CHECK (max_agents BETWEEN 0 AND {MAX_LIMIT}),\n"
            f"  max_desktops integer CONSTRAINT plans_desktops_check CHECK (max_desktops BETWEEN 0 AND {MAX_LIMIT}),\n"
            f"  max_concurrent_tasks integer CONSTRAINT plans_concurrent_check CHECK (max_concurrent_tasks BETWEEN 1 AND {MAX_LIMIT}),\n"
            "  active boolean NOT NULL DEFAULT true,\n"
            "  updated_by uuid NOT NULL,\n"
            "  updated_at timestamptz NOT NULL DEFAULT pg_catalog.now()\n"
            ")",
        ),
        _s(
            "subscriptions (one per client)",
            f"CREATE TABLE {SUBSCRIPTIONS} (\n"
            f"  tenant_id uuid PRIMARY KEY REFERENCES {_TENANTS} (id),\n"
            f"  plan_code text NOT NULL REFERENCES {PLANS} (code),\n"
            f"  state text NOT NULL CONSTRAINT subscriptions_state_check CHECK (state IN ({', '.join(repr(s) for s in STATES)})),\n"
            "  grace_days integer NOT NULL DEFAULT 7 CONSTRAINT subscriptions_grace_check CHECK (grace_days BETWEEN 0 AND 90),\n"
            "  grace_until timestamptz,\n"
            "  current_period_end timestamptz,\n"
            "  changed_by uuid NOT NULL,\n"
            "  changed_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT subscriptions_grace_rule CHECK ((state = 'past_due') = (grace_until IS NOT NULL))\n"
            ")",
        ),
        _s("entitlements: the desktop limit", f"ALTER TABLE {ENTITLEMENTS} ADD COLUMN max_desktops integer CONSTRAINT tenant_entitlements_max_desktops CHECK (max_desktops BETWEEN 0 AND {MAX_LIMIT}), ADD COLUMN max_concurrent_tasks integer CONSTRAINT tenant_entitlements_max_concurrent CHECK (max_concurrent_tasks BETWEEN 1 AND {MAX_LIMIT})"),
        *_protect(PLANS),
        *_protect(SUBSCRIPTIONS),
        _app_policy(SUBSCRIPTIONS, "su1_subscriptions_select", "SELECT"),
        _s("subscriptions: the application role reads its own row", f"GRANT SELECT ON TABLE {SUBSCRIPTIONS} TO {APP_ROLE}"),
        _s("subscriptions and plans: the application role cannot write (asserted)", _NO_APP_WRITE),
        _admin_policy(PLANS, "pl1_plans_select", "SELECT", "true", None),
        _admin_policy(PLANS, "pl1_plans_insert", "INSERT", None, "true"),
        _admin_policy(PLANS, "pl1_plans_update", "UPDATE", "true", "true"),
        _admin_policy(SUBSCRIPTIONS, "pl1_subscriptions_admin_select", "SELECT", f"tenant_id = {_TENANT}", None),
        _admin_policy(SUBSCRIPTIONS, "pl1_subscriptions_admin_insert", "INSERT", None, f"tenant_id = {_TENANT}"),
        _admin_policy(SUBSCRIPTIONS, "pl1_subscriptions_admin_update", "UPDATE", f"tenant_id = {_TENANT}", f"tenant_id = {_TENANT}"),
        _s("plans: grants to the staff function", f"GRANT SELECT (code, name, mailboxes_enabled, max_agents, max_desktops, max_concurrent_tasks, active, updated_by, updated_at), INSERT (code, name, mailboxes_enabled, max_agents, max_desktops, max_concurrent_tasks, active, updated_by), UPDATE (name, mailboxes_enabled, max_agents, max_desktops, max_concurrent_tasks, active, updated_by, updated_at) ON TABLE {PLANS} TO {ADMIN_DEFINER_ROLE}"),
        _s("subscriptions: grants to the staff function", f"GRANT SELECT (tenant_id, plan_code, state, grace_days, grace_until), INSERT (tenant_id, plan_code, state, grace_days, grace_until, changed_by), UPDATE (plan_code, state, grace_days, grace_until, changed_by, changed_at) ON TABLE {SUBSCRIPTIONS} TO {ADMIN_DEFINER_ROLE}"),
        _s("entitlements: the staff function also writes the desktop limit", f"GRANT SELECT (max_desktops, max_concurrent_tasks), INSERT (max_desktops, max_concurrent_tasks), UPDATE (max_desktops, max_concurrent_tasks) ON TABLE {ENTITLEMENTS} TO {ADMIN_DEFINER_ROLE}"),
    )  # fmt: skip
    out += _as(
        SEC_OWNER_ROLE,
        _s("revoke the temporary schema grant", f"REVOKE USAGE ON SCHEMA {SCHEMA_SEC} FROM {OWNER_ROLE}"),
        _s("revoke the temporary function grant", f"REVOKE EXECUTE ON FUNCTION {CLAIMS} FROM {OWNER_ROLE}"),
    )  # fmt: skip
    out += _as(
        ADMIN_DEFINER_ROLE,
        *_function(SET_PLAN_FN, "set_plan", _SET_PLAN_SQL),
        *_function(SUSPEND_FN, "suspend_for_subscription", _SUSPEND_SQL, app=False),
        *_function(SET_SUB_FN, "set_subscription", _SET_SUB_SQL),
        *_function(GRACE_FN, "enforce_grace", _GRACE_SQL),
    )
    return out


def downgrade_statements() -> list[Statement]:
    """Refuses while any plan or subscription exists. The entitlement column goes with the rollback."""
    out = _as(OWNER_ROLE, _s("refuse while plans or subscriptions exist", _DOWNGRADE_GUARD))
    out += _as(
        ADMIN_DEFINER_ROLE,
        _s("drop enforce_grace", f"DROP FUNCTION {GRACE_FN}"),
        _s("drop set_subscription", f"DROP FUNCTION {SET_SUB_FN}"),
        _s("drop suspend_for_subscription", f"DROP FUNCTION {SUSPEND_FN}"),
        _s("drop set_plan", f"DROP FUNCTION {SET_PLAN_FN}"),
    )
    out += _as(
        OWNER_ROLE,
        _s("drop subscriptions", f"DROP TABLE {SUBSCRIPTIONS}"),
        _s("drop plans", f"DROP TABLE {PLANS}"),
        _s(
            "drop the desktop limit",
            f"ALTER TABLE {ENTITLEMENTS} DROP COLUMN max_desktops, DROP COLUMN max_concurrent_tasks",
        ),
    )
    return out


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
