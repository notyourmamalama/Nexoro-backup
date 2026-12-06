# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``ad11_0001``: per-client features and limits, set by platform staff (S5-T09).

* ``nexoro.tenant_entitlements``: at most one row per client: ``mailboxes_enabled`` (may the client make mailboxes) and
  ``max_agents`` (NULL means no limit). No row means the defaults: everything on, no limit. The application role may
  only READ its own client's row (forced RLS); the staff function's role writes it.
* ``nexoro_admin.set_entitlements(tenant, mailboxes_enabled, max_agents)``: the checklist of the earlier staff functions
  (signed context for that workspace, one-use ``admin`` claim of version 1, purpose ``platform_set_entitlements`` naming
  exactly these arguments, an ACTIVE platform admin, one audit row with the old and new values). Refusals: ``42501`` not
  authorised, ``22023`` unknown workspace or a limit outside 0..1000000.

The API enforces them: ``app.entitlements`` reads the row inside the transaction that creates an agent or a mailbox."""

from typing import Final

from app.admin.permission_sql import REVISION as PREVIOUS_REVISION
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
from app.db.tenant_sql import CLAIMS, CURRENT_TENANT, acl_check
from app.skills.sql import _policy as _app_policy
from app.skills.sql import _protect

REVISION: Final = "ad11_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

VERSION: Final = 1
PURPOSE: Final = "platform_set_entitlements"
MAX_AGENTS: Final = 1_000_000
TABLE: Final = f"{SCHEMA_APP}.tenant_entitlements"
SET_FN: Final = f"{SCHEMA_ADMIN}.set_entitlements(uuid, boolean, integer)"
_TENANT: Final = f"(SELECT c.tenant_id FROM {CLAIMS} AS c)"
_OWN: Final = f"tenant_id = {_TENANT}"
POLICIES: Final = (("SELECT", _OWN, None), ("INSERT", None, _OWN), ("UPDATE", _OWN, _OWN))
GRANTS: Final = (
    "SELECT (tenant_id, mailboxes_enabled, max_agents)",
    "INSERT (tenant_id, mailboxes_enabled, max_agents, updated_by)",
    "UPDATE (mailboxes_enabled, max_agents, updated_by, updated_at)",
)


def policy_name(command: str) -> str:
    return f"ad11_tenant_entitlements_{command.lower()}"


def _refuse(code: str, why: str) -> str:
    return f"RAISE EXCEPTION USING ERRCODE = '{code}', MESSAGE = 'ad11: {why}';"


_SET_SQL = f"""CREATE FUNCTION {SET_FN.split("(")[0]}(p_tenant uuid, p_mailboxes boolean, p_max_agents integer) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
  v_user uuid;
  v_tenant uuid;
  v_part text;
  v_claim jsonb;
  v_nonce uuid;
  v_old_mailboxes boolean;
  v_old_max integer;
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
     OR v_claim->'mailboxes' IS DISTINCT FROM pg_catalog.to_jsonb(p_mailboxes)
     OR v_claim->'max_agents' IS DISTINCT FROM pg_catalog.to_jsonb(p_max_agents)
     OR v_claim->>'nonce' IS NULL THEN
    {_refuse("42501", "no signed authorisation for this change")}
  END IF;
  v_nonce := (v_claim->>'nonce')::uuid;
  PERFORM 1 FROM {_USERS} WHERE id = v_user AND is_active AND is_platform_admin;
  IF NOT FOUND THEN
    {_refuse("42501", "not an active platform administrator")}
  END IF;
  IF p_mailboxes IS NULL OR (p_max_agents IS NOT NULL AND (p_max_agents < 0 OR p_max_agents > {MAX_AGENTS})) THEN
    {_refuse("22023", "invalid details")}
  END IF;
  PERFORM 1 FROM {_TENANTS} AS t WHERE t.id = p_tenant;
  IF NOT FOUND THEN
    {_refuse("22023", "no such workspace")}
  END IF;
  SELECT e.mailboxes_enabled, e.max_agents INTO v_old_mailboxes, v_old_max FROM {TABLE} AS e WHERE e.tenant_id = p_tenant;
  IF NOT FOUND THEN
    v_old_mailboxes := true;
    INSERT INTO {TABLE} (tenant_id, mailboxes_enabled, max_agents, updated_by) VALUES (p_tenant, p_mailboxes, p_max_agents, v_user);
  ELSE
    UPDATE {TABLE} SET mailboxes_enabled = p_mailboxes, max_agents = p_max_agents, updated_by = v_user, updated_at = pg_catalog.now() WHERE tenant_id = p_tenant;
  END IF;
  INSERT INTO {AUDIT} (admin_user_id, function, detail, nonce)
  VALUES (v_user, 'set_entitlements', pg_catalog.jsonb_build_object('tenant_id', p_tenant, 'mailboxes_from', v_old_mailboxes, 'mailboxes_to', p_mailboxes, 'max_agents_from', v_old_max, 'max_agents_to', p_max_agents), v_nonce);
END
$fn$"""

_NO_APP_WRITE = f"""DO $do$
BEGIN
  IF pg_catalog.has_any_column_privilege('{APP_ROLE}', '{TABLE}', 'INSERT')
     OR pg_catalog.has_any_column_privilege('{APP_ROLE}', '{TABLE}', 'UPDATE')
     OR pg_catalog.has_table_privilege('{APP_ROLE}', '{TABLE}', 'DELETE') THEN
    RAISE EXCEPTION 'ad11: the application role must only read entitlements';
  END IF;
END
$do$"""


def upgrade_statements() -> list[Statement]:
    out = _as(
        SEC_OWNER_ROLE,
        _s("temporary: owner may reference the claims (schema)", f"GRANT USAGE ON SCHEMA {SCHEMA_SEC} TO {OWNER_ROLE}"),
        _s("temporary: owner may reference the claims (function)", f"GRANT EXECUTE ON FUNCTION {CLAIMS} TO {OWNER_ROLE}"),
        _s("temporary: owner may reference the tenant (function)", f"GRANT EXECUTE ON FUNCTION {CURRENT_TENANT} TO {OWNER_ROLE}"),
    )  # fmt: skip
    out += _as(
        OWNER_ROLE,
        _s(
            "tenant entitlements (at most one row per client)",
            f"CREATE TABLE {TABLE} (\n"
            f"  tenant_id uuid PRIMARY KEY REFERENCES {_TENANTS} (id),\n"
            "  mailboxes_enabled boolean NOT NULL DEFAULT true,\n"
            f"  max_agents integer CONSTRAINT tenant_entitlements_max_agents CHECK (max_agents BETWEEN 0 AND {MAX_AGENTS}),\n"
            "  updated_by uuid NOT NULL,\n"
            "  updated_at timestamptz NOT NULL DEFAULT pg_catalog.now()\n"
            ")",
        ),
        *_protect(TABLE),
        _app_policy(TABLE, "en1_tenant_entitlements_select", "SELECT"),
        _s("entitlements: the application role reads its own row", f"GRANT SELECT ON TABLE {TABLE} TO {APP_ROLE}"),
        _s("entitlements: the application role cannot write (asserted)", _NO_APP_WRITE),
        *[
            _s(f"admin policy: {c.lower()} on entitlements", f"CREATE POLICY {policy_name(c)} ON {TABLE} AS PERMISSIVE FOR {c} TO {ADMIN_DEFINER_ROLE}" + (f" USING ({u})" if u else "") + (f" WITH CHECK ({k})" if k else ""))
            for c, u, k in POLICIES
        ],
        *[_s(f"admin function: {g.split(' ')[0].lower()} on entitlements", f"GRANT {g} ON TABLE {TABLE} TO {ADMIN_DEFINER_ROLE}") for g in GRANTS],
    )  # fmt: skip
    out += _as(
        SEC_OWNER_ROLE,
        _s("revoke the temporary schema grant", f"REVOKE USAGE ON SCHEMA {SCHEMA_SEC} FROM {OWNER_ROLE}"),
        _s("revoke the temporary claims grant", f"REVOKE EXECUTE ON FUNCTION {CLAIMS} FROM {OWNER_ROLE}"),
        _s("revoke the temporary tenant grant", f"REVOKE EXECUTE ON FUNCTION {CURRENT_TENANT} FROM {OWNER_ROLE}"),
    )  # fmt: skip
    out += _as(
        ADMIN_DEFINER_ROLE,
        _s("set_entitlements", _SET_SQL),
        _s("set_entitlements: nobody by default", f"REVOKE ALL ON FUNCTION {SET_FN} FROM {_NOBODY}"),
        _s("set_entitlements: the application role", f"GRANT EXECUTE ON FUNCTION {SET_FN} TO {APP_ROLE}"),
        _s("set_entitlements: privileges (asserted)", acl_check(SET_FN, (APP_ROLE,), ADMIN_DEFINER_ROLE)),
    )  # fmt: skip
    return out


def downgrade_statements() -> list[Statement]:
    out = _as(ADMIN_DEFINER_ROLE, _s("drop set_entitlements", f"DROP FUNCTION {SET_FN}"))
    out += _as(
        OWNER_ROLE,
        _s("drop the entitlements (policies and grants go with it)", f"DROP TABLE {TABLE}"),
    )
    return out


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
