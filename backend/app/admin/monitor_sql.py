# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``ad12_0001``: platform staff read a client's agents, queue, task traces, errors and usage (S5-T10).

Two READ functions in ``nexoro_admin`` returning ``jsonb``, each with the checklist of the earlier staff functions
(signed context for the workspace, one-use ``admin`` claim of version 1 naming the purpose and exactly these arguments,
an ACTIVE platform admin, one audit row per read in the same transaction):

- ``monitor_tenant(tenant, window)`` (purpose ``platform_monitor_tenant``): the client's agents (state flags only), task
  counts per status, failed or retried tasks counted per error code, the newest ``window`` tasks (1..100), and token and
  call usage totals per agent and category.
- ``monitor_task(tenant, task)`` (purpose ``platform_monitor_task``): one task with its steps and its event types in order.

METADATA ONLY: ids, statuses, fixed error codes, counts, timings and usage totals. Never a title, description, input,
output, error message, event data, name or instruction, because those are the client's own words. Staff gain no standing
in the workspace: rights go to the admin function's role only, as column grants and policies tied to the signed
context's workspace. Refusals: ``42501`` not authorised, ``22023`` invalid details or an unknown task."""

from typing import Final

from app.admin.entitlement_sql import REVISION as PREVIOUS_REVISION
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
from app.usage.sql import RECORDS

REVISION: Final = "ad12_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

VERSION: Final = 1
MAX_WINDOW: Final = 100
TENANT_PURPOSE: Final = "platform_monitor_tenant"
TASK_PURPOSE: Final = "platform_monitor_task"
TENANT_FN: Final = f"{SCHEMA_ADMIN}.monitor_tenant(uuid, integer)"
TASK_FN: Final = f"{SCHEMA_ADMIN}.monitor_task(uuid, uuid)"

_TENANT: Final = f"(SELECT c.tenant_id FROM {CLAIMS} AS c)"
_OWN: Final = f"tenant_id = {_TENANT}"
# agents, tasks and steps already have a staff SELECT policy (ad3, ad2); only these are new
POLICIES: Final = ((EVENTS, "SELECT", _OWN, None), (RECORDS, "SELECT", _OWN, None))
# only columns no earlier revision granted, so a downgrade here never removes an earlier right
GRANTS: Final = (
    (AGENTS, "SELECT (enabled, created_at)"),
    (
        TASKS,
        "SELECT (max_attempts, origin, depth, parent_task_id, error_code, created_at, started_at, completed_at)",
    ),
    (STEPS, "SELECT (step_order, agent_id, error_code, created_at, started_at, completed_at)"),
    (EVENTS, "SELECT (seq, tenant_id, task_id, type, agent_id, created_at)"),
    (RECORDS, "SELECT (tenant_id, category, unit, quantity, agent_id)"),
)


def policy_name(table: str, command: str) -> str:
    return f"ad12_{table.rsplit('.', 1)[-1]}_{command.lower()}"


def _refuse(code: str, why: str) -> str:
    return f"RAISE EXCEPTION USING ERRCODE = '{code}', MESSAGE = 'ad12: {why}';"


def _preamble(purpose: str, claim_checks: str) -> str:
    return f"""  SELECT c.user_id, c.tenant_id INTO v_user, v_tenant FROM {CLAIMS} AS c;
  IF NOT FOUND OR v_tenant IS DISTINCT FROM p_tenant THEN
    {_refuse("42501", "no signed context for this workspace")}
  END IF;
  v_part := pg_catalog.translate(pg_catalog.split_part(pg_catalog.current_setting('app.ctx', true), '.', 2), '-_', '+/');
  v_claim := pg_catalog.convert_from(pg_catalog.decode(
    pg_catalog.rpad(v_part, (pg_catalog.length(v_part) + 3) / 4 * 4, '='), 'base64'), 'UTF8')::jsonb->'admin';
  IF v_claim IS NULL OR pg_catalog.jsonb_typeof(v_claim) <> 'object'
     OR v_claim->'v' IS DISTINCT FROM pg_catalog.to_jsonb({VERSION})
     OR v_claim->>'purpose' IS DISTINCT FROM '{purpose}'
     OR v_claim->>'tenant' IS DISTINCT FROM p_tenant::text{claim_checks}
     OR v_claim->>'nonce' IS NULL THEN
    {_refuse("42501", "no signed authorisation for this read")}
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
  v_nonce uuid;
  v_out jsonb;"""

_TASK_FIELDS = """'id', t.id, 'agent_id', t.agent_id, 'status', t.status, 'error_code', t.error_code, 'attempts', t.attempts,
        'max_attempts', t.max_attempts, 'origin', t.origin, 'depth', t.depth, 'parent_task_id', t.parent_task_id,
        'created_at', t.created_at, 'started_at', t.started_at, 'completed_at', t.completed_at"""

_TENANT_SQL = f"""CREATE FUNCTION {TENANT_FN.split("(")[0]}(p_tenant uuid, p_window integer) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
{_DECLARE}
BEGIN
{_preamble(TENANT_PURPOSE, chr(10) + "     OR v_claim->'window' IS DISTINCT FROM pg_catalog.to_jsonb(p_window)")}
  IF p_window IS NULL OR p_window < 1 OR p_window > {MAX_WINDOW} THEN
    {_refuse("22023", "invalid details")}
  END IF;
  SELECT pg_catalog.jsonb_build_object(
    'agents', COALESCE((SELECT pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object('id', a.id, 'coordinator', a.coordinator, 'lifecycle', a.lifecycle,
        'enabled', a.enabled, 'staff_stopped', a.staff_stopped, 'created_at', a.created_at) ORDER BY a.created_at, a.id)
      FROM {AGENTS} AS a WHERE a.tenant_id = p_tenant), '[]'::jsonb),
    'queue', COALESCE((SELECT pg_catalog.jsonb_object_agg(q.status, q.n)
      FROM (SELECT t.status, pg_catalog.count(*) AS n FROM {TASKS} AS t WHERE t.tenant_id = p_tenant GROUP BY t.status) AS q), '{{}}'::jsonb),
    'errors', COALESCE((SELECT pg_catalog.jsonb_object_agg(e.error_code, e.n)
      FROM (SELECT t.error_code, pg_catalog.count(*) AS n FROM {TASKS} AS t WHERE t.tenant_id = p_tenant AND t.error_code IS NOT NULL GROUP BY t.error_code) AS e), '{{}}'::jsonb),
    'recent', COALESCE((SELECT pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object({_TASK_FIELDS}) ORDER BY t.created_at DESC, t.id)
      FROM (SELECT x.id, x.agent_id, x.status, x.error_code, x.attempts, x.max_attempts, x.origin, x.depth, x.parent_task_id, x.created_at, x.started_at, x.completed_at FROM {TASKS} AS x WHERE x.tenant_id = p_tenant ORDER BY x.created_at DESC, x.id LIMIT p_window) AS t), '[]'::jsonb),
    'usage', COALESCE((SELECT pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object('agent_id', u.agent_id, 'category', u.category, 'unit', u.unit, 'quantity', u.q) ORDER BY u.agent_id, u.category)
      FROM (SELECT r.agent_id, r.category, r.unit, pg_catalog.sum(r.quantity) AS q FROM {RECORDS} AS r WHERE r.tenant_id = p_tenant GROUP BY r.agent_id, r.category, r.unit) AS u), '[]'::jsonb)
  ) INTO v_out;
  INSERT INTO {AUDIT} (admin_user_id, function, detail, nonce)
  VALUES (v_user, 'monitor_tenant', pg_catalog.jsonb_build_object('tenant_id', p_tenant, 'window', p_window), v_nonce);
  RETURN v_out;
END
$fn$"""

_TASK_SQL = f"""CREATE FUNCTION {TASK_FN.split("(")[0]}(p_tenant uuid, p_task uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
{_DECLARE}
BEGIN
{_preamble(TASK_PURPOSE, chr(10) + "     OR v_claim->>'task' IS DISTINCT FROM p_task::text")}
  IF p_task IS NULL THEN
    {_refuse("22023", "invalid details")}
  END IF;
  SELECT pg_catalog.jsonb_build_object(
    'task', pg_catalog.jsonb_build_object({_TASK_FIELDS}),
    'steps', COALESCE((SELECT pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object('id', s.id, 'step_order', s.step_order, 'agent_id', s.agent_id, 'status', s.status,
        'error_code', s.error_code, 'created_at', s.created_at, 'started_at', s.started_at, 'completed_at', s.completed_at) ORDER BY s.step_order)
      FROM {STEPS} AS s WHERE s.tenant_id = p_tenant AND s.task_id = p_task), '[]'::jsonb),
    'events', COALESCE((SELECT pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object('seq', ev.seq, 'type', ev.type, 'agent_id', ev.agent_id, 'created_at', ev.created_at) ORDER BY ev.seq)
      FROM (SELECT y.seq, y.type, y.agent_id, y.created_at FROM {EVENTS} AS y WHERE y.tenant_id = p_tenant AND y.task_id = p_task ORDER BY y.seq LIMIT 200) AS ev), '[]'::jsonb)
  ) INTO v_out FROM {TASKS} AS t WHERE t.tenant_id = p_tenant AND t.id = p_task;
  IF v_out IS NULL THEN
    {_refuse("22023", "no such task in this workspace")}
  END IF;
  INSERT INTO {AUDIT} (admin_user_id, function, detail, nonce)
  VALUES (v_user, 'monitor_task', pg_catalog.jsonb_build_object('tenant_id', p_tenant, 'task_id', p_task), v_nonce);
  RETURN v_out;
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
    for name, fn, sql in (
        ("monitor_tenant", TENANT_FN, _TENANT_SQL),
        ("monitor_task", TASK_FN, _TASK_SQL),
    ):
        out += _as(
            ADMIN_DEFINER_ROLE,
            _s(name, sql),
            _s(f"{name}: nobody by default", f"REVOKE ALL ON FUNCTION {fn} FROM {_NOBODY}"),
            _s(f"{name}: the application role", f"GRANT EXECUTE ON FUNCTION {fn} TO {APP_ROLE}"),
            _s(f"{name}: privileges (asserted)", acl_check(fn, (APP_ROLE,), ADMIN_DEFINER_ROLE)),
        )  # fmt: skip
    return out


def downgrade_statements() -> list[Statement]:
    out = _as(
        ADMIN_DEFINER_ROLE,
        _s("drop monitor_tenant", f"DROP FUNCTION {TENANT_FN}"),
        _s("drop monitor_task", f"DROP FUNCTION {TASK_FN}"),
    )
    out += _as(
        OWNER_ROLE,
        *[_s(f"revoke from the admin function: {table}", f"REVOKE {what} ON TABLE {table} FROM {ADMIN_DEFINER_ROLE}") for table, what in GRANTS],
        *[_s(f"drop admin policy on {table}", f"DROP POLICY {policy_name(table, c)} ON {table}") for table, c, _, _ in POLICIES],
    )  # fmt: skip
    return out


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
