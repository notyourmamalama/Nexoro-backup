# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``wn1_0001``: a workspace has a name, and staff list every client (S10-T01, S9-T07).

* ``nexoro.workspace_names``: rows are only added and the newest is the name, so who changed it and when is kept. Every
  active member reads its own workspace's rows; only an ``owner`` adds one (asked of the database, not of the
  application); the application can change or delete none.
* ``nexoro_admin.set_workspace_name(tenant, name)`` and ``nexoro_admin.list_tenants(status, tenant, limit, offset)``:
  staff functions with the ``pl1_0001`` checklist (signed context, one-use claim naming exactly the arguments, active
  platform admin, one ``audit_logs`` row per call).

``list_tenants`` needs the first policies that show staff more than one client. They ask for an active platform admin
themselves: a context signed for no workspace by anyone else (the worker's discovery) sees nothing.
It returns a client's id, name, status and creation time: never its owner, members, agents, tasks or plan."""

from typing import Final

from app.admin.contract_sql import REVISION as PREVIOUS_REVISION
from app.admin.plan_sql import _DECLARE, NIL, _function, _guard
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
from app.db.principal_sql import _TENANTS, _USERS, _as, _s
from app.db.role_write_sql import CURRENT_ROLE
from app.db.tenant_sql import CLAIMS, CURRENT_TENANT
from app.skills.sql import _policy as _app_policy
from app.skills.sql import _protect

REVISION: Final = "wn1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION
TABLE: Final = f"{SCHEMA_APP}.workspace_names"
SET_FN: Final = f"{SCHEMA_ADMIN}.set_workspace_name(uuid, text)"
LIST_FN: Final = f"{SCHEMA_ADMIN}.list_tenants(text, uuid, integer, integer)"
MAX_LIMIT: Final = 100

# Code points that are invisible, break the line or turn the text around. The two joiners (8204, 8205) stay allowed:
# Persian, Hindi and many emoji need them. The same list is in ``app.workspace_names``; a test compares both.
UNCLEAN: Final = (
    (1, 31), (127, 159), (173, 173), (1564, 1564), (8203, 8203), (8206, 8207), (8232, 8238), (8288, 8303),
    (65279, 65279), (917504, 917631),
)  # fmt: skip
_CLASS = " || ".join(
    f"pg_catalog.chr({a})" if a == b else f"pg_catalog.chr({a}) || '-' || pg_catalog.chr({b})"
    for a, b in UNCLEAN
)


def clean_rule(column: str, most: int) -> str:
    """The CHECK for a name people read: trimmed, 1 to ``most`` characters, none of them unclean."""
    return f"{column} = pg_catalog.btrim({column}) AND pg_catalog.length({column}) BETWEEN 1 AND {most} AND {column} !~ ('[' || {_CLASS} || ']')"


_CLEAN = clean_rule("name", 80)

_TENANT: Final = f"(SELECT c.tenant_id FROM {CLAIMS} AS c)"
_STAFF_EVERYWHERE: Final = (
    f"{_TENANT} = '{NIL}'::uuid AND EXISTS (SELECT 1 FROM {_USERS} AS u "
    f"WHERE u.id = (SELECT c.user_id FROM {CLAIMS} AS c) AND u.is_active AND u.is_platform_admin)"
)
_BORROWED: Final = (CLAIMS, CURRENT_TENANT, CURRENT_ROLE)  # named in the policies the owner creates


def _refuse(code: str, why: str) -> str:
    return f"RAISE EXCEPTION USING ERRCODE = '{code}', MESSAGE = 'wn1: {why}';"


def _newest(tenant: str) -> str:
    return (
        f"(SELECT n.name FROM {TABLE} AS n WHERE n.tenant_id = {tenant} "
        "ORDER BY n.number DESC LIMIT 1)"
    )


_SET_SQL = f"""CREATE FUNCTION {SET_FN.split("(")[0]}(p_tenant uuid, p_name text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
{_DECLARE}
  v_old text;
BEGIN
  {
    _guard(
        "platform_set_workspace_name",
        "v_tenant IS DISTINCT FROM p_tenant",
        '''
     OR v_claim->>'tenant' IS DISTINCT FROM p_tenant::text
     OR v_claim->>'name' IS DISTINCT FROM p_name''',
    )
}
  PERFORM 1 FROM {_TENANTS} AS t WHERE t.id = p_tenant;
  IF NOT FOUND OR p_name IS NULL THEN
    {_refuse("22023", "no such workspace or no name")}
  END IF;
  v_old := {_newest("p_tenant")};
  IF v_old IS DISTINCT FROM p_name THEN
    INSERT INTO {TABLE} (tenant_id, name, set_by) VALUES (p_tenant, p_name, v_user);
  END IF;
  INSERT INTO {AUDIT} (admin_user_id, function, detail, nonce)
  VALUES (v_user, 'set_workspace_name', pg_catalog.jsonb_build_object('tenant_id', p_tenant, 'from', v_old, 'to', p_name), v_nonce);
END
$fn$"""

# shortcut: counts and sorts the whole table per read, add an index on created_at past some 100,000 workspaces
_LIST_SQL = f"""CREATE FUNCTION {
    LIST_FN.split("(")[0]
}(p_status text, p_tenant uuid, p_limit integer, p_offset integer) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
{_DECLARE}
  v_out jsonb;
BEGIN
  {
    _guard(
        "platform_list_tenants",
        f"v_tenant IS DISTINCT FROM '{NIL}'::uuid",
        '''
     OR v_claim->>'status' IS DISTINCT FROM p_status
     OR v_claim->>'tenant' IS DISTINCT FROM p_tenant::text
     OR v_claim->'limit' IS DISTINCT FROM pg_catalog.to_jsonb(p_limit)
     OR v_claim->'offset' IS DISTINCT FROM pg_catalog.to_jsonb(p_offset)''',
    )
}
  IF p_limit IS NULL OR p_limit < 1 OR p_limit > {MAX_LIMIT} OR p_offset IS NULL OR p_offset < 0
     OR (p_status IS NOT NULL AND p_status NOT IN ('active', 'suspended')) THEN
    {_refuse("22023", "invalid details")}
  END IF;
  SELECT pg_catalog.jsonb_build_object(
    'active', (SELECT pg_catalog.count(*) FROM {_TENANTS} AS t WHERE t.status = 'active'),
    'suspended', (SELECT pg_catalog.count(*) FROM {_TENANTS} AS t WHERE t.status = 'suspended'),
    'tenants', COALESCE((SELECT pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object('id', p.id, 'name', {
    _newest("p.id")
}, 'status', p.status, 'created_at', p.created_at) ORDER BY p.created_at DESC, p.id)
      FROM (SELECT t.id, t.status, t.created_at FROM {_TENANTS} AS t
        WHERE (p_status IS NULL OR t.status = p_status) AND (p_tenant IS NULL OR t.id = p_tenant)
        ORDER BY t.created_at DESC, t.id LIMIT p_limit OFFSET p_offset) AS p), '[]'::jsonb)
  ) INTO v_out;
  INSERT INTO {AUDIT} (admin_user_id, function, detail, nonce)
  VALUES (v_user, 'list_tenants', pg_catalog.jsonb_build_object('status', p_status, 'tenant_id', p_tenant, 'limit', p_limit, 'offset', p_offset, 'rows', pg_catalog.jsonb_array_length(v_out->'tenants')), v_nonce);
  RETURN v_out;
END
$fn$"""

_DOWNGRADE_GUARD = f"""DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM {TABLE}) THEN
    RAISE EXCEPTION 'wn1 rollback refused: names are stored';
  END IF;
END
$do$"""


def _staff_policy(name: str, table: str, command: str, rule: str) -> Statement:
    return _s(
        f"staff policy: {name}",
        f"CREATE POLICY {name} ON {table} AS PERMISSIVE FOR {command} TO {ADMIN_DEFINER_ROLE} {rule}",
    )


def upgrade_statements() -> list[Statement]:
    out = _as(
        SEC_OWNER_ROLE,
        _s("temporary: owner may reference the claims (schema)", f"GRANT USAGE ON SCHEMA {SCHEMA_SEC} TO {OWNER_ROLE}"),
        *(_s(f"temporary: owner may reference {fn}", f"GRANT EXECUTE ON FUNCTION {fn} TO {OWNER_ROLE}") for fn in _BORROWED),
    )  # fmt: skip
    out += _as(
        OWNER_ROLE,
        _s(
            "workspace names (rows are only added; the newest is the name)",
            f"CREATE TABLE {TABLE} (\n"
            "  number bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,\n"
            f"  tenant_id uuid NOT NULL REFERENCES {_TENANTS} (id),\n"
            f"  name text NOT NULL CONSTRAINT workspace_names_clean CHECK ({_CLEAN}),\n"
            "  set_by uuid NOT NULL,\n"
            "  set_at timestamptz NOT NULL DEFAULT pg_catalog.now()\n"
            ")",
        ),
        _s("workspace names: the newest of one client", f"CREATE INDEX workspace_names_newest ON {TABLE} (tenant_id, number DESC)"),
        *_protect(TABLE),
        _app_policy(TABLE, "wn1_app_select", "SELECT"),
        _s("workspace names: an owner adds one", f"CREATE POLICY wn1_app_insert ON {TABLE} AS PERMISSIVE FOR INSERT TO {APP_ROLE} WITH CHECK (tenant_id = (SELECT {CURRENT_TENANT}) AND (SELECT {CURRENT_ROLE}) = 'owner')"),
        _s("workspace names: the application role reads and adds", f"GRANT SELECT, INSERT (tenant_id, name, set_by) ON TABLE {TABLE} TO {APP_ROLE}"),
        _staff_policy("wn1_staff_select", TABLE, "SELECT", f"USING (tenant_id = {_TENANT} OR ({_STAFF_EVERYWHERE}))"),
        _staff_policy("wn1_staff_insert", TABLE, "INSERT", f"WITH CHECK (tenant_id = {_TENANT})"),
        _s("workspace names: the staff functions read and add", f"GRANT SELECT (number, tenant_id, name), INSERT (tenant_id, name, set_by) ON TABLE {TABLE} TO {ADMIN_DEFINER_ROLE}"),
        _staff_policy("wn1_staff_tenants_select", _TENANTS, "SELECT", f"USING ({_STAFF_EVERYWHERE})"),
        _s("workspaces: the creation time", f"GRANT SELECT (created_at) ON TABLE {_TENANTS} TO {ADMIN_DEFINER_ROLE}"),
    )  # fmt: skip
    out += _as(
        SEC_OWNER_ROLE,
        _s("revoke the temporary schema grant", f"REVOKE USAGE ON SCHEMA {SCHEMA_SEC} FROM {OWNER_ROLE}"),
        *(_s(f"revoke the temporary grant on {fn}", f"REVOKE EXECUTE ON FUNCTION {fn} FROM {OWNER_ROLE}") for fn in _BORROWED),
    )  # fmt: skip
    out += _as(
        ADMIN_DEFINER_ROLE,
        *_function(SET_FN, "set_workspace_name", _SET_SQL),
        *_function(LIST_FN, "list_tenants", _LIST_SQL),
    )
    return out


def downgrade_statements() -> list[Statement]:
    """Refuses while a name is stored. Forced RLS hides rows from the owner, so it is lifted for the look only."""
    out = _as(
        OWNER_ROLE,
        _s("look without forced RLS", f"ALTER TABLE {TABLE} NO FORCE ROW LEVEL SECURITY"),
        _s("refuse while a name is stored", _DOWNGRADE_GUARD),
    )
    out += _as(
        ADMIN_DEFINER_ROLE,
        *(_s(f"drop {fn}", f"DROP FUNCTION {fn}") for fn in (LIST_FN, SET_FN)),
    )
    out += _as(
        OWNER_ROLE,
        _s("revoke the creation time", f"REVOKE SELECT (created_at) ON TABLE {_TENANTS} FROM {ADMIN_DEFINER_ROLE}"),
        _s("drop the staff list policy", f"DROP POLICY wn1_staff_tenants_select ON {_TENANTS}"),
        _s("drop the names (policies and grants go with them)", f"DROP TABLE {TABLE}"),
    )  # fmt: skip
    return out


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
