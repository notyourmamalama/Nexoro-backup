# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``tm1_0001``: an owner manages the people of their own workspace (S10-T02).

Four functions of ``nexoro_admin_definer``; the application still cannot write a membership itself. Each takes the
workspace and the caller from the signed context only and asks the database whether the caller is an active ``owner``.
They answer with a fixed word, and nothing is written unless it is ``ok``.

* ``list_members()``: people with their role, and the newest history rows.
* ``record_invite(user)``: counts one invitation BEFORE an email is sent (NULL: an address nobody has an id for yet).
* ``add_member(user, role)``: as ``member`` or ``viewer``, never ``owner``; a removed person can come back.
* ``change_member(user, role)``: a new role, or NULL to remove. The last active owner can be neither.

Service accounts (the worker, the inbound mail identity) are members or viewers that no owner added, so they have no
history row: they are never listed or changed. Changes in one workspace wait for each other, and the caller's role is
read after the wait, so two owners cannot remove each other at once.

``nexoro.member_events`` is the history: rows are only added, the application has no right on it, and it holds no
email address. Rollback refuses while it has a row."""

from typing import Final

from app.admin.name_sql import REVISION as PREVIOUS_REVISION
from app.admin.plan_sql import _function
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import (
    ADMIN_DEFINER_ROLE,
    OWNER_ROLE,
    SCHEMA_ADMIN,
    SCHEMA_APP,
    SCHEMA_SEC,
    SEC_OWNER_ROLE,
)
from app.db.principal_sql import _MEMBERSHIPS, _TENANTS, _USERS, _as, _s
from app.db.role_write_sql import CURRENT_ROLE
from app.db.tenant_sql import CLAIMS
from app.skills.sql import _protect

REVISION: Final = "tm1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION
TABLE: Final = f"{SCHEMA_APP}.member_events"
LIST_FN: Final = f"{SCHEMA_ADMIN}.list_members()"
INVITE_FN: Final = f"{SCHEMA_ADMIN}.record_invite(uuid)"
ADD_FN: Final = f"{SCHEMA_ADMIN}.add_member(uuid, text)"
CHANGE_FN: Final = f"{SCHEMA_ADMIN}.change_member(uuid, text)"
MAX_INVITES: Final = 20  # in 24 hours, per workspace
MAX_PEOPLE: Final = 50  # per workspace
HISTORY: Final = 30

_TENANT: Final = f"(SELECT c.tenant_id FROM {CLAIMS} AS c)"
_USER: Final = f"(SELECT c.user_id FROM {CLAIMS} AS c)"
_MINE: Final = f"tenant_id = {_TENANT}"
# an owner may learn whether the account they name is staff or switched off; nobody else sees another user's row
_BY_AN_OWNER: Final = (
    f"EXISTS (SELECT 1 FROM {_MEMBERSHIPS} AS m WHERE m.user_id = {_USER} "
    f"AND m.tenant_id = {_TENANT} AND m.role = 'owner' AND m.status = 'active')"
)
_PERSON: Final = (
    "m.tenant_id = v_tenant AND m.status = 'active' AND (m.role = 'owner' OR EXISTS "
    f"(SELECT 1 FROM {TABLE} AS e WHERE e.tenant_id = v_tenant AND e.user_id = m.user_id))"
)
_IS_FULL: Final = (
    f"(SELECT pg_catalog.count(*) FROM {_MEMBERSHIPS} AS m WHERE {_PERSON}) >= {MAX_PEOPLE}"
)


def _sql(fn: str, arguments: str, returns: str, declare: str, body: str) -> str:
    return f"""CREATE FUNCTION {fn.split("(")[0]}({arguments}) RETURNS {returns}
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
  v_user uuid;
  v_tenant uuid;
{declare}BEGIN
  SELECT c.user_id, c.tenant_id INTO v_user, v_tenant FROM {CLAIMS} AS c;
  IF NOT FOUND THEN
    RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'tm1: no signed context';
  END IF;
  PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('members:' || v_tenant::text, 0));
  IF {CURRENT_ROLE} IS DISTINCT FROM 'owner' THEN
    RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'tm1: owners only';
  END IF;
{body}
END
$fn$"""


_LIST_SQL = _sql(
    LIST_FN,
    "",
    "jsonb",
    "",
    f"""  RETURN pg_catalog.jsonb_build_object(
    'people', COALESCE((SELECT pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object('user_id', m.user_id, 'role', m.role)
      ORDER BY m.created_at, m.user_id) FROM {_MEMBERSHIPS} AS m WHERE {_PERSON}), '[]'::jsonb),
    'history', COALESCE((SELECT pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object('user_id', h.user_id, 'action', h.action,
      'role', h.role, 'by', h.by_user, 'at', h.at) ORDER BY h.number DESC)
      FROM (SELECT * FROM {TABLE} AS e WHERE e.tenant_id = v_tenant AND e.user_id IS NOT NULL
        ORDER BY e.number DESC LIMIT {HISTORY}) AS h), '[]'::jsonb));""",
)

_INVITE_SQL = _sql(
    INVITE_FN,
    "p_user uuid",
    "text",
    "",
    f"""  IF p_user IS NOT NULL THEN
    PERFORM 1 FROM {_MEMBERSHIPS} AS m WHERE m.user_id = p_user AND {_PERSON};
    IF NOT FOUND THEN
      RETURN 'unknown';
    END IF;
  ELSIF {_IS_FULL} THEN
    RETURN 'full';
  END IF;
  IF (SELECT pg_catalog.count(*) FROM {TABLE} AS e WHERE e.tenant_id = v_tenant AND e.action = 'invited'
      AND e.at > pg_catalog.now() - INTERVAL '24 hours') >= {MAX_INVITES} THEN
    RETURN 'limit';
  END IF;
  INSERT INTO {TABLE} (tenant_id, user_id, action, by_user) VALUES (v_tenant, p_user, 'invited', v_user);
  RETURN 'ok';""",
)

_ADD_SQL = _sql(
    ADD_FN,
    "p_user uuid, p_role text",
    "text",
    "  v_status text;\n",
    f"""  IF p_user IS NULL OR p_role IS NULL OR p_role NOT IN ('member', 'viewer') THEN
    RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'tm1: a person and the role member or viewer are required';
  END IF;
  SELECT m.status INTO v_status FROM {_MEMBERSHIPS} AS m WHERE m.user_id = p_user AND m.tenant_id = v_tenant;
  IF FOUND AND v_status <> 'revoked' THEN
    RETURN 'exists';
  END IF;
  PERFORM 1 FROM {_USERS} AS u WHERE u.id = p_user AND (u.is_platform_admin OR NOT u.is_active);
  IF FOUND THEN
    RETURN 'refused';
  END IF;
  IF {_IS_FULL} THEN
    RETURN 'full';
  END IF;
  IF v_status IS NULL THEN
    INSERT INTO {_USERS} (id) VALUES (p_user) ON CONFLICT DO NOTHING;
    INSERT INTO {_MEMBERSHIPS} (user_id, tenant_id, role, status) VALUES (p_user, v_tenant, p_role, 'active');
  ELSE
    UPDATE {_MEMBERSHIPS} SET role = p_role, status = 'active' WHERE user_id = p_user AND tenant_id = v_tenant;
  END IF;
  INSERT INTO {TABLE} (tenant_id, user_id, action, role, by_user) VALUES (v_tenant, p_user, 'added', p_role, v_user);
  RETURN 'ok';""",
)

_CHANGE_SQL = _sql(
    CHANGE_FN,
    "p_user uuid, p_role text",
    "text",
    "  v_role text;\n",
    f"""  IF p_user IS NULL OR (p_role IS NOT NULL AND p_role NOT IN ('owner', 'member', 'viewer')) THEN
    RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'tm1: a person and a known role are required';
  END IF;
  SELECT m.role INTO v_role FROM {_MEMBERSHIPS} AS m WHERE m.user_id = p_user AND {_PERSON};
  IF NOT FOUND THEN
    RETURN 'unknown';
  END IF;
  IF v_role = p_role THEN
    RETURN 'ok';
  END IF;
  IF v_role = 'owner' AND NOT EXISTS (SELECT 1 FROM {_MEMBERSHIPS} AS m JOIN {_USERS} AS u ON u.id = m.user_id
      WHERE m.tenant_id = v_tenant AND m.user_id <> p_user AND m.role = 'owner' AND m.status = 'active' AND u.is_active) THEN
    RETURN 'last_owner';
  END IF;
  IF p_role IS NULL THEN
    UPDATE {_MEMBERSHIPS} SET status = 'revoked' WHERE user_id = p_user AND tenant_id = v_tenant;
  ELSE
    UPDATE {_MEMBERSHIPS} SET role = p_role WHERE user_id = p_user AND tenant_id = v_tenant;
  END IF;
  INSERT INTO {TABLE} (tenant_id, user_id, action, role, by_user)
  VALUES (v_tenant, p_user, CASE WHEN p_role IS NULL THEN 'removed' ELSE 'role_changed' END, p_role, v_user);
  RETURN 'ok';""",
)

FUNCTIONS: Final = (
    (LIST_FN, "list_members", _LIST_SQL),
    (INVITE_FN, "record_invite", _INVITE_SQL),
    (ADD_FN, "add_member", _ADD_SQL),
    (CHANGE_FN, "change_member", _CHANGE_SQL),
)
# (name, table, command, rule), all for the functions' owner and the signed workspace only
POLICIES: Final = (
    ("tm1_events_select", TABLE, "SELECT", f"USING ({_MINE})"),
    ("tm1_events_insert", TABLE, "INSERT", f"WITH CHECK ({_MINE} AND by_user = {_USER})"),
    ("tm1_memberships_select", _MEMBERSHIPS, "SELECT", f"USING ({_MINE})"),
    ("tm1_memberships_insert", _MEMBERSHIPS, "INSERT", f"WITH CHECK ({_MINE} AND role IN ('member', 'viewer') AND status = 'active')"),
    ("tm1_memberships_update", _MEMBERSHIPS, "UPDATE", f"USING ({_MINE}) WITH CHECK ({_MINE} AND status IN ('active', 'revoked'))"),
    ("tm1_users_select", _USERS, "SELECT", f"USING ({_BY_AN_OWNER})"),
)  # fmt: skip
GRANTS: Final = (
    (TABLE, "SELECT, INSERT (tenant_id, user_id, action, role, by_user)"),
    (_MEMBERSHIPS, "SELECT (user_id, tenant_id, role, status, created_at), UPDATE (role, status)"),
)

_DOWNGRADE_GUARD = f"""DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM {TABLE}) THEN
    RAISE EXCEPTION 'tm1 rollback refused: the history of members is stored';
  END IF;
END
$do$"""


def upgrade_statements() -> list[Statement]:
    out = _as(
        SEC_OWNER_ROLE,
        _s("member functions: read the caller's role", f"GRANT EXECUTE ON FUNCTION {CURRENT_ROLE} TO {ADMIN_DEFINER_ROLE}"),
        _s("temporary: owner may reference the claims (schema)", f"GRANT USAGE ON SCHEMA {SCHEMA_SEC} TO {OWNER_ROLE}"),
        _s("temporary: owner may reference the claims (function)", f"GRANT EXECUTE ON FUNCTION {CLAIMS} TO {OWNER_ROLE}"),
    )  # fmt: skip
    out += _as(
        OWNER_ROLE,
        _s(
            "member history (rows are only added)",
            f"CREATE TABLE {TABLE} (\n"
            "  number bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,\n"
            f"  tenant_id uuid NOT NULL REFERENCES {_TENANTS} (id),\n"
            "  user_id uuid,\n"
            "  action text NOT NULL CONSTRAINT member_events_action_check "
            "CHECK (action IN ('invited', 'added', 'role_changed', 'removed')),\n"
            "  role text CONSTRAINT member_events_role_check CHECK (role IN ('owner', 'member', 'viewer')),\n"
            "  by_user uuid NOT NULL,\n"
            "  at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT member_events_person_check CHECK (user_id IS NOT NULL OR action = 'invited')\n"
            ")",
        ),
        _s("member history: the newest of one client", f"CREATE INDEX member_events_newest ON {TABLE} (tenant_id, number DESC)"),
        *_protect(TABLE),
        *(
            _s(f"member policy: {name}", f"CREATE POLICY {name} ON {table} AS PERMISSIVE FOR {command} TO {ADMIN_DEFINER_ROLE} {rule}")
            for name, table, command, rule in POLICIES
        ),
        *(_s(f"member functions: {table}", f"GRANT {what} ON TABLE {table} TO {ADMIN_DEFINER_ROLE}") for table, what in GRANTS),
    )  # fmt: skip
    out += _as(
        SEC_OWNER_ROLE,
        _s("revoke the temporary schema grant", f"REVOKE USAGE ON SCHEMA {SCHEMA_SEC} FROM {OWNER_ROLE}"),
        _s("revoke the temporary function grant", f"REVOKE EXECUTE ON FUNCTION {CLAIMS} FROM {OWNER_ROLE}"),
    )  # fmt: skip
    out += _as(
        ADMIN_DEFINER_ROLE, *(s for fn, label, sql in FUNCTIONS for s in _function(fn, label, sql))
    )
    return out


def downgrade_statements() -> list[Statement]:
    """Refuses while history is stored. Forced RLS hides rows from the owner, so it is lifted for the look only."""
    out = _as(
        OWNER_ROLE,
        _s("look without forced RLS", f"ALTER TABLE {TABLE} NO FORCE ROW LEVEL SECURITY"),
        _s("refuse while history is stored", _DOWNGRADE_GUARD),
    )
    out += _as(
        ADMIN_DEFINER_ROLE, *(_s(f"drop {label}", f"DROP FUNCTION {fn}") for fn, label, _ in FUNCTIONS)
    )  # fmt: skip
    out += _as(
        OWNER_ROLE,
        *(_s(f"drop {name}", f"DROP POLICY {name} ON {table}") for name, table, _, _ in POLICIES if table != TABLE),
        _s("memberships: revoke the new rights", f"REVOKE {GRANTS[1][1]} ON TABLE {_MEMBERSHIPS} FROM {ADMIN_DEFINER_ROLE}"),
        _s("drop the history (policies and grants go with it)", f"DROP TABLE {TABLE}"),
    )  # fmt: skip
    out += _as(
        SEC_OWNER_ROLE,
        _s("member functions: no longer read the role", f"REVOKE EXECUTE ON FUNCTION {CURRENT_ROLE} FROM {ADMIN_DEFINER_ROLE}"),
    )  # fmt: skip
    return out


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
