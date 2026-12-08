# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``dp1_0001`` (S8-T07): the worker finds its clients in the database, and each client has a service user.

Owner decisions D1-D4 (2026-12-08, ``docs/S8-T07_DISPATCH_DB_DESIGN.md``). No new role: everything belongs to the
existing ``nexoro_admin_definer`` and follows the checklist of ``ad1``-``ad4``.

* ``nexoro.dispatch_targets (tenant_id, service_user_id)``: one row per served client. Owned by ``nexoro_owner``, forced
  RLS, no access for ``nexoro_app``; only the staff function's role has a policy.
* ``nexoro_admin.enroll_dispatch(tenant, service_user)``: staff only (the signed context names an ACTIVE PLATFORM ADMIN
  read from ``users`` and the workspace; its ``admin`` claim is version 1, purpose ``platform_enroll_dispatch`` and names
  exactly these arguments plus a one-use nonce). In one transaction it inserts the NEW user (an id that already exists is
  refused, so an owner or a staff account can never be enrolled as a service user), its active ``member`` membership and
  the target row, and one ``audit_logs`` row. A repeat for the same pair returns quietly; another service user for the
  same workspace is refused.
* ``nexoro_admin.dispatch_targets()``: the pairs to serve, for a context that names the NIL workspace and carries an
  ``admin`` claim of purpose ``dispatch_discovery``. Read-only, so no nonce and no audit row. The database cannot tell the
  dispatcher's key from the API's (D2): the claim only shows the caller meant discovery. A suspended workspace stays
  listed; the dispatcher's own checks rest it, as they already do.

Refusals: ``42501`` not authorised, ``22023`` bad argument. The downgrade refuses while any target exists."""

from typing import Final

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
from app.db.principal_sql import _MEMBERSHIPS, _NOBODY, _USERS, _as, _s
from app.db.role_write_sql import REVISION as PREVIOUS_REVISION
from app.db.tenant_sql import CLAIMS, acl_check

REVISION: Final = "dp1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

ENROLL_PURPOSE: Final = "platform_enroll_dispatch"
DISCOVERY_PURPOSE: Final = "dispatch_discovery"
VERSION: Final = 1
NIL: Final = "00000000-0000-0000-0000-000000000000"
TARGETS: Final = f"{SCHEMA_APP}.dispatch_targets"
ENROLL_FN: Final = f"{SCHEMA_ADMIN}.enroll_dispatch(uuid, uuid)"
LIST_FN: Final = f"{SCHEMA_ADMIN}.dispatch_targets()"
MEMBER_POLICY: Final = "dp1_memberships_insert_member"

_TENANT: Final = f"(SELECT c.tenant_id FROM {CLAIMS} AS c)"


def _refuse(code: str, why: str) -> str:
    return f"RAISE EXCEPTION USING ERRCODE = '{code}', MESSAGE = 'dp1: {why}';"


# the admin claim of the token, believed only after the claims function verified the same token
_CLAIM = """pg_catalog.convert_from(pg_catalog.decode(
    pg_catalog.rpad(v_part, (pg_catalog.length(v_part) + 3) / 4 * 4, '='), 'base64'), 'UTF8')::jsonb->'admin'"""
_PART = "pg_catalog.translate(pg_catalog.split_part(pg_catalog.current_setting('app.ctx', true), '.', 2), '-_', '+/')"

_ENROLL_SQL = f"""CREATE FUNCTION {ENROLL_FN.split("(")[0]}(p_tenant uuid, p_service_user uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
  v_user uuid;
  v_tenant uuid;
  v_part text;
  v_claim jsonb;
  v_nonce uuid;
  v_existing uuid;
BEGIN
  SELECT c.user_id, c.tenant_id INTO v_user, v_tenant FROM {CLAIMS} AS c;
  IF NOT FOUND OR v_tenant IS DISTINCT FROM p_tenant THEN
    {_refuse("42501", "no signed context for this workspace")}
  END IF;
  v_part := {_PART};
  v_claim := {_CLAIM};
  IF v_claim IS NULL OR pg_catalog.jsonb_typeof(v_claim) <> 'object'
     OR v_claim->'v' IS DISTINCT FROM pg_catalog.to_jsonb({VERSION})
     OR v_claim->>'purpose' IS DISTINCT FROM '{ENROLL_PURPOSE}'
     OR v_claim->>'tenant' IS DISTINCT FROM p_tenant::text
     OR v_claim->>'service_user' IS DISTINCT FROM p_service_user::text
     OR v_claim->>'nonce' IS NULL THEN
    {_refuse("42501", "no signed authorisation for this workspace")}
  END IF;
  v_nonce := (v_claim->>'nonce')::uuid;
  PERFORM 1 FROM {_USERS} WHERE id = v_user AND is_active AND is_platform_admin;
  IF NOT FOUND THEN
    {_refuse("42501", "not an active platform administrator")}
  END IF;
  IF p_tenant IS NULL OR p_service_user IS NULL OR p_tenant = '{NIL}'::uuid OR p_service_user = '{NIL}'::uuid THEN
    {_refuse("22023", "a workspace and a service user are required")}
  END IF;
  SELECT t.service_user_id INTO v_existing FROM {TARGETS} AS t WHERE t.tenant_id = p_tenant;
  IF FOUND THEN
    IF v_existing = p_service_user THEN
      RETURN;
    END IF;
    {_refuse("22023", "this workspace already has a service user")}
  END IF;

  INSERT INTO {_USERS} (id) VALUES (p_service_user);
  INSERT INTO {_MEMBERSHIPS} (user_id, tenant_id, role, status) VALUES (p_service_user, p_tenant, 'member', 'active');
  INSERT INTO {TARGETS} (tenant_id, service_user_id) VALUES (p_tenant, p_service_user);
  INSERT INTO {AUDIT} (admin_user_id, function, detail, nonce)
  VALUES (v_user, 'enroll_dispatch', pg_catalog.jsonb_build_object('tenant_id', p_tenant, 'service_user', p_service_user), v_nonce);
END
$fn$"""

_LIST_SQL = f"""CREATE FUNCTION {LIST_FN.replace("()", "")}() RETURNS TABLE (target_tenant uuid, target_user uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
  v_tenant uuid;
  v_part text;
  v_claim jsonb;
BEGIN
  SELECT c.tenant_id INTO v_tenant FROM {CLAIMS} AS c;
  IF NOT FOUND OR v_tenant IS DISTINCT FROM '{NIL}'::uuid THEN
    {_refuse("42501", "no signed global context")}
  END IF;
  v_part := {_PART};
  v_claim := {_CLAIM};
  IF v_claim IS NULL OR pg_catalog.jsonb_typeof(v_claim) <> 'object'
     OR v_claim->'v' IS DISTINCT FROM pg_catalog.to_jsonb({VERSION})
     OR v_claim->>'purpose' IS DISTINCT FROM '{DISCOVERY_PURPOSE}' THEN
    {_refuse("42501", "no signed authorisation for discovery")}
  END IF;
  RETURN QUERY SELECT t.tenant_id, t.service_user_id FROM {TARGETS} AS t ORDER BY t.created_at, t.tenant_id;
END
$fn$"""

_DOWNGRADE_GUARD = f"""DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM {TARGETS}) THEN
    RAISE EXCEPTION 'dp1 downgrade refused: dispatch targets exist';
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
        _s(
            "dispatch targets",
            f"CREATE TABLE {TARGETS} (\n"
            f"  tenant_id uuid PRIMARY KEY REFERENCES {SCHEMA_APP}.tenants (id),\n"
            f"  service_user_id uuid NOT NULL CONSTRAINT dispatch_targets_user_key UNIQUE REFERENCES {_USERS} (id),\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now()\n"
            ")",
        ),
        _s("dispatch targets: enable RLS", f"ALTER TABLE {TARGETS} ENABLE ROW LEVEL SECURITY"),
        _s("dispatch targets: force RLS", f"ALTER TABLE {TARGETS} FORCE ROW LEVEL SECURITY"),
        _s("dispatch targets: nobody by default", f"REVOKE ALL ON TABLE {TARGETS} FROM {_NOBODY}, {APP_ROLE}"),
        _s("dispatch targets: staff function reads", f"CREATE POLICY dp1_targets_select ON {TARGETS} AS PERMISSIVE FOR SELECT TO {ADMIN_DEFINER_ROLE} USING (true)"),
        _s("dispatch targets: staff function enrols", f"CREATE POLICY dp1_targets_insert ON {TARGETS} AS PERMISSIVE FOR INSERT TO {ADMIN_DEFINER_ROLE} WITH CHECK (tenant_id = {_TENANT})"),
        _s("dispatch targets: grants", f"GRANT SELECT (tenant_id, service_user_id, created_at), INSERT (tenant_id, service_user_id) ON TABLE {TARGETS} TO {ADMIN_DEFINER_ROLE}"),
        _s("memberships: staff function may add the service member", f"CREATE POLICY {MEMBER_POLICY} ON {_MEMBERSHIPS} AS PERMISSIVE FOR INSERT TO {ADMIN_DEFINER_ROLE} WITH CHECK (tenant_id = {_TENANT} AND role = 'member' AND status = 'active')"),
    )  # fmt: skip
    out += _as(
        SEC_OWNER_ROLE,
        _s("revoke the temporary schema grant", f"REVOKE USAGE ON SCHEMA {SCHEMA_SEC} FROM {OWNER_ROLE}"),
        _s("revoke the temporary function grant", f"REVOKE EXECUTE ON FUNCTION {CLAIMS} FROM {OWNER_ROLE}"),
    )  # fmt: skip
    out += _as(
        ADMIN_DEFINER_ROLE,
        _s("enroll_dispatch", _ENROLL_SQL),
        _s("enroll_dispatch: nobody by default", f"REVOKE ALL ON FUNCTION {ENROLL_FN} FROM {_NOBODY}"),
        _s("enroll_dispatch: the application role", f"GRANT EXECUTE ON FUNCTION {ENROLL_FN} TO {APP_ROLE}"),
        _s("enroll_dispatch: privileges (asserted)", acl_check(ENROLL_FN, (APP_ROLE,), ADMIN_DEFINER_ROLE)),
        _s("dispatch_targets", _LIST_SQL),
        _s("dispatch_targets: nobody by default", f"REVOKE ALL ON FUNCTION {LIST_FN} FROM {_NOBODY}"),
        _s("dispatch_targets: the application role", f"GRANT EXECUTE ON FUNCTION {LIST_FN} TO {APP_ROLE}"),
        _s("dispatch_targets: privileges (asserted)", acl_check(LIST_FN, (APP_ROLE,), ADMIN_DEFINER_ROLE)),
    )  # fmt: skip
    return out


def downgrade_statements() -> list[Statement]:
    out = _as(OWNER_ROLE, _s("refuse while targets exist", _DOWNGRADE_GUARD))
    out += _as(
        ADMIN_DEFINER_ROLE,
        _s("drop dispatch_targets", f"DROP FUNCTION {LIST_FN}"),
        _s("drop enroll_dispatch", f"DROP FUNCTION {ENROLL_FN}"),
    )
    out += _as(
        OWNER_ROLE,
        _s("drop the member policy", f"DROP POLICY {MEMBER_POLICY} ON {_MEMBERSHIPS}"),
        _s("drop the targets table (policies and grants go with it)", f"DROP TABLE {TARGETS}"),
    )
    return out


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
