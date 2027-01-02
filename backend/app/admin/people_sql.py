# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``ac1_0001``: a person has a name (S10-T03).

``nexoro.users.display_name``, one per person. The application has no right on the column; two functions of
``nexoro_admin_definer`` take the person and the workspace from the signed context only:

* ``set_my_name(name)``: the caller's own name, never anyone else's.
* ``people_names()``: the names of everyone who is or was in this workspace, so old history stays readable.

Both need an active membership. Rollback refuses while a name is stored."""

from typing import Final

from app.admin.member_sql import REVISION as PREVIOUS_REVISION
from app.admin.name_sql import clean_rule
from app.admin.plan_sql import _function
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import (
    ADMIN_DEFINER_ROLE,
    OWNER_ROLE,
    SCHEMA_ADMIN,
    SCHEMA_SEC,
    SEC_OWNER_ROLE,
)
from app.db.principal_sql import _MEMBERSHIPS, _USERS, _as, _s
from app.db.role_write_sql import CURRENT_ROLE
from app.db.tenant_sql import CLAIMS

REVISION: Final = "ac1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION
SET_FN: Final = f"{SCHEMA_ADMIN}.set_my_name(text)"
NAMES_FN: Final = f"{SCHEMA_ADMIN}.people_names()"

_ME: Final = f"id = (SELECT c.user_id FROM {CLAIMS} AS c)"
# the table is named in full inside the sub-query: a bare ``id`` would not be this row's
_COLLEAGUE: Final = (
    f"EXISTS (SELECT 1 FROM {_MEMBERSHIPS} AS m WHERE m.user_id = {_USERS}.id "
    f"AND m.tenant_id = (SELECT c.tenant_id FROM {CLAIMS} AS c))"
)


def _sql(fn: str, arguments: str, returns: str, body: str) -> str:
    return f"""CREATE FUNCTION {fn.split("(")[0]}({arguments}) RETURNS {returns}
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
  v_user uuid;
  v_tenant uuid;
BEGIN
  SELECT c.user_id, c.tenant_id INTO v_user, v_tenant FROM {CLAIMS} AS c;
  IF NOT FOUND OR {CURRENT_ROLE} IS NULL THEN
    RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'ac1: members only';
  END IF;
{body}
END
$fn$"""


_SET_SQL = _sql(
    SET_FN,
    "p_name text",
    "void",
    f"""  IF p_name IS NULL THEN
    RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'ac1: a name is required';
  END IF;
  UPDATE {_USERS} SET display_name = p_name WHERE id = v_user;
  IF NOT FOUND THEN
    RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'ac1: no such person';
  END IF;""",
)
_NAMES_SQL = _sql(
    NAMES_FN,
    "",
    "jsonb",
    f"""  RETURN COALESCE((SELECT pg_catalog.jsonb_object_agg(u.id, u.display_name)
    FROM {_MEMBERSHIPS} AS m JOIN {_USERS} AS u ON u.id = m.user_id
    WHERE m.tenant_id = v_tenant AND u.display_name IS NOT NULL), '{{}}'::jsonb);""",
)
FUNCTIONS: Final = (
    (SET_FN, "set_my_name", _SET_SQL),
    (NAMES_FN, "people_names", _NAMES_SQL),
)
POLICIES: Final = (
    ("ac1_users_select", "SELECT", f"USING ({_ME} OR {_COLLEAGUE})"),
    ("ac1_users_update", "UPDATE", f"USING ({_ME}) WITH CHECK ({_ME})"),
)

_DOWNGRADE_GUARD = f"""DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM {_USERS} WHERE display_name IS NOT NULL) THEN
    RAISE EXCEPTION 'ac1 rollback refused: names are stored';
  END IF;
END
$do$"""


def upgrade_statements() -> list[Statement]:
    out = _as(
        SEC_OWNER_ROLE,
        _s("temporary: owner may reference the claims (schema)", f"GRANT USAGE ON SCHEMA {SCHEMA_SEC} TO {OWNER_ROLE}"),
        _s("temporary: owner may reference the claims (function)", f"GRANT EXECUTE ON FUNCTION {CLAIMS} TO {OWNER_ROLE}"),
    )  # fmt: skip
    out += _as(
        OWNER_ROLE,
        _s("people: a name", f"ALTER TABLE {_USERS} ADD COLUMN display_name text CONSTRAINT users_display_name_clean CHECK ({clean_rule('display_name', 60)})"),
        *(
            _s(f"people policy: {name}", f"CREATE POLICY {name} ON {_USERS} AS PERMISSIVE FOR {command} TO {ADMIN_DEFINER_ROLE} {rule}")
            for name, command, rule in POLICIES
        ),
        _s("people: the functions read and write the name", f"GRANT SELECT (display_name), UPDATE (display_name) ON TABLE {_USERS} TO {ADMIN_DEFINER_ROLE}"),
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
    """Refuses while a name is stored. Forced RLS hides rows from the owner, so it is lifted for the look only."""
    out = _as(
        OWNER_ROLE,
        _s("look without forced RLS", f"ALTER TABLE {_USERS} NO FORCE ROW LEVEL SECURITY"),
        _s("refuse while a name is stored", _DOWNGRADE_GUARD),
        _s("force RLS again", f"ALTER TABLE {_USERS} FORCE ROW LEVEL SECURITY"),
    )
    out += _as(
        ADMIN_DEFINER_ROLE, *(_s(f"drop {label}", f"DROP FUNCTION {fn}") for fn, label, _ in FUNCTIONS)
    )  # fmt: skip
    out += _as(
        OWNER_ROLE,
        *(_s(f"drop {name}", f"DROP POLICY {name} ON {_USERS}") for name, _, _ in POLICIES),
        _s("drop the name (its grants go with it)", f"ALTER TABLE {_USERS} DROP COLUMN display_name"),
    )  # fmt: skip
    return out


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
