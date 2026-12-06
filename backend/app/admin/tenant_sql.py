# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``ad1_0001``: platform staff create a client workspace (DS-14, DECISIONS S4 admin functions).

The whole creation is ONE function, ``nexoro_admin.create_tenant(tenant, owner, status, token_limit)``, owned by the
non-login role ``nexoro_admin_definer`` (no BYPASSRLS). ``nexoro_app`` may execute it and cannot insert a tenant any
other way. Following the S4 checklist:

* Authorisation: the first step needs the signed context (``verified_tenant_claims``: signature, this transaction,
  expiry) to name a user who is an ACTIVE PLATFORM ADMIN in ``users`` (never a token claim), and its ``admin`` claim to
  be version 1, purpose ``platform_create_tenant`` and to name exactly these arguments and a nonce. The tenant in the
  context is the NEW tenant: it has no members, so the context grants the staff user nothing in any workspace.
* The role's own privileges are narrow: policies tie every row it can write to the signed tenant; it can insert a user
  with ``id`` only (so never a staff or inactive user), and read only its own signed user's flags.
* One ``audit_logs`` row per call, in the same transaction; a failed audit fails the call. The table is append-only: no
  role but the function's owner can insert, none can update or delete. The nonce is unique, so a context is used once.

Refusals: ``42501`` not authorised, ``22023`` bad argument. The downgrade refuses once an audit row exists.
Not known to the database: whether the owner user exists in the sign-in provider."""

from typing import Final

from app.comms.relink_sql import REVISION as PREVIOUS_REVISION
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
from app.db.principal_sql import _MEMBERSHIPS, _NOBODY, _TENANTS, _USERS, _as, _s
from app.db.tenant_sql import CLAIMS, acl_check
from app.usage.budget_sql import BUDGETS

REVISION: Final = "ad1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

PURPOSE: Final = "platform_create_tenant"
VERSION: Final = 1
CREATE_FN: Final = f"{SCHEMA_ADMIN}.create_tenant(uuid, uuid, text, bigint)"
AUDIT: Final = f"{SCHEMA_APP}.audit_logs"

_TENANT: Final = f"(SELECT c.tenant_id FROM {CLAIMS} AS c)"
_USER: Final = f"(SELECT c.user_id FROM {CLAIMS} AS c)"

# (table, command, USING, WITH CHECK) for the function's owner
POLICIES: Final = (
    (_USERS, "SELECT", f"id = {_USER}", None),
    (_USERS, "INSERT", None, f"{_USER} IS NOT NULL"),
    (_TENANTS, "INSERT", None, f"id = {_TENANT}"),
    (
        _MEMBERSHIPS,
        "INSERT",
        None,
        f"tenant_id = {_TENANT} AND role = 'owner' AND status = 'active'",
    ),
    (BUDGETS, "INSERT", None, f"tenant_id = {_TENANT} AND scope = 'tenant'"),
    (AUDIT, "INSERT", None, f"admin_user_id = {_USER}"),
)
GRANTS: Final = (
    (_USERS, "SELECT (id, is_active, is_platform_admin), INSERT (id)"),
    (_TENANTS, "INSERT (id, status)"),
    (_MEMBERSHIPS, "INSERT (user_id, tenant_id, role, status)"),
    (BUDGETS, "INSERT (tenant_id, scope, token_limit, created_by)"),
    (AUDIT, "INSERT (admin_user_id, function, detail, nonce)"),
)


def policy_name(table: str, command: str) -> str:
    return f"ad1_{table.rsplit('.', 1)[-1]}_{command.lower()}"


def _refuse(code: str, why: str) -> str:
    return f"RAISE EXCEPTION USING ERRCODE = '{code}', MESSAGE = 'ad1: {why}';"


_CREATE_SQL = f"""CREATE FUNCTION {CREATE_FN.split("(")[0]}(p_tenant uuid, p_owner uuid, p_status text, p_token_limit bigint) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
  v_user uuid;
  v_tenant uuid;
  v_part text;
  v_claim jsonb;
  v_nonce uuid;
BEGIN
  SELECT c.user_id, c.tenant_id INTO v_user, v_tenant FROM {CLAIMS} AS c;
  IF NOT FOUND OR v_tenant IS DISTINCT FROM p_tenant THEN
    {_refuse("42501", "no signed context for this workspace")}
  END IF;
  -- verified just above, so the payload of this same token can be believed
  v_part := pg_catalog.translate(pg_catalog.split_part(pg_catalog.current_setting('app.ctx', true), '.', 2), '-_', '+/');
  v_claim := pg_catalog.convert_from(pg_catalog.decode(
    pg_catalog.rpad(v_part, (pg_catalog.length(v_part) + 3) / 4 * 4, '='), 'base64'), 'UTF8')::jsonb->'admin';
  IF v_claim IS NULL OR pg_catalog.jsonb_typeof(v_claim) <> 'object'
     OR v_claim->'v' IS DISTINCT FROM pg_catalog.to_jsonb({VERSION})
     OR v_claim->>'purpose' IS DISTINCT FROM '{PURPOSE}'
     OR v_claim->>'tenant' IS DISTINCT FROM p_tenant::text
     OR v_claim->>'owner' IS DISTINCT FROM p_owner::text
     OR v_claim->>'status' IS DISTINCT FROM p_status
     OR COALESCE(v_claim->>'token_limit', '') IS DISTINCT FROM COALESCE(p_token_limit::text, '')
     OR v_claim->>'nonce' IS NULL THEN
    {_refuse("42501", "no signed authorisation for this workspace")}
  END IF;
  v_nonce := (v_claim->>'nonce')::uuid;
  PERFORM 1 FROM {_USERS} WHERE id = v_user AND is_active AND is_platform_admin;
  IF NOT FOUND THEN
    {_refuse("42501", "not an active platform administrator")}
  END IF;
  IF p_owner IS NULL OR p_status NOT IN ('active', 'suspended') OR (p_token_limit IS NOT NULL AND p_token_limit <= 0) THEN
    {_refuse("22023", "invalid workspace details")}
  END IF;

  INSERT INTO {_TENANTS} (id, status) VALUES (p_tenant, p_status);
  INSERT INTO {_USERS} (id) VALUES (p_owner) ON CONFLICT DO NOTHING;
  INSERT INTO {_MEMBERSHIPS} (user_id, tenant_id, role, status) VALUES (p_owner, p_tenant, 'owner', 'active');
  IF p_token_limit IS NOT NULL THEN
    INSERT INTO {BUDGETS} (tenant_id, scope, token_limit, created_by) VALUES (p_tenant, 'tenant', p_token_limit, v_user);
  END IF;
  INSERT INTO {AUDIT} (admin_user_id, function, detail, nonce)
  VALUES (v_user, 'create_tenant', pg_catalog.jsonb_build_object('tenant_id', p_tenant, 'owner', p_owner, 'status', p_status, 'token_limit', p_token_limit), v_nonce);
END
$fn$"""


def _policy(table: str, command: str, using: str | None, check: str | None) -> Statement:
    clauses = (f" USING ({using})" if using else "") + (f" WITH CHECK ({check})" if check else "")
    return _s(
        f"admin policy: {command.lower()} on {table}",
        f"CREATE POLICY {policy_name(table, command)} ON {table} AS PERMISSIVE FOR {command} TO {ADMIN_DEFINER_ROLE}{clauses}",
    )


_NO_APP_ACCESS = f"""DO $do$
BEGIN
  IF pg_catalog.has_table_privilege('{APP_ROLE}', '{AUDIT}', 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER') THEN
    RAISE EXCEPTION 'ad1 invariant: the application role can reach {AUDIT}';
  END IF;
END
$do$"""


def upgrade_statements() -> list[Statement]:
    out = _as(
        SEC_OWNER_ROLE,
        _s("admin definer: use the claims schema", f"GRANT USAGE ON SCHEMA {SCHEMA_SEC} TO {ADMIN_DEFINER_ROLE}"),
        _s("admin definer: verify the signed context", f"GRANT EXECUTE ON FUNCTION {CLAIMS} TO {ADMIN_DEFINER_ROLE}"),
        _s("temporary: owner may reference the claims (schema)", f"GRANT USAGE ON SCHEMA {SCHEMA_SEC} TO {OWNER_ROLE}"),
        _s("temporary: owner may reference the claims (function)", f"GRANT EXECUTE ON FUNCTION {CLAIMS} TO {OWNER_ROLE}"),
    )  # fmt: skip
    out += _as(
        OWNER_ROLE,
        _s("admin definer: use the data schema", f"GRANT USAGE ON SCHEMA {SCHEMA_APP} TO {ADMIN_DEFINER_ROLE}"),
        _s(
            "audit log (append-only)",
            f"CREATE TABLE {AUDIT} (\n"
            "  id uuid PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),\n"
            "  at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  admin_user_id uuid NOT NULL,\n"
            "  function text NOT NULL,\n"
            "  detail jsonb NOT NULL,\n"
            "  nonce uuid NOT NULL CONSTRAINT audit_logs_nonce_key UNIQUE\n"
            ")",
        ),
        _s("audit log: enable RLS", f"ALTER TABLE {AUDIT} ENABLE ROW LEVEL SECURITY"),
        _s("audit log: force RLS", f"ALTER TABLE {AUDIT} FORCE ROW LEVEL SECURITY"),
        _s("audit log: nobody by default", f"REVOKE ALL ON TABLE {AUDIT} FROM {_NOBODY}, {APP_ROLE}"),
        _s("audit log: the application role has no access (asserted)", _NO_APP_ACCESS),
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
        _s("create_tenant", _CREATE_SQL),
        _s("create_tenant: nobody by default", f"REVOKE ALL ON FUNCTION {CREATE_FN} FROM {_NOBODY}"),
        _s("create_tenant: the application role", f"GRANT EXECUTE ON FUNCTION {CREATE_FN} TO {APP_ROLE}"),
        _s("create_tenant: privileges (asserted)", acl_check(CREATE_FN, (APP_ROLE,), ADMIN_DEFINER_ROLE)),
    )  # fmt: skip
    return out


_DOWNGRADE_GUARD = f"""DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM {AUDIT}) THEN
    RAISE EXCEPTION 'ad1 downgrade refused: audit records exist';
  END IF;
END
$do$"""


def downgrade_statements() -> list[Statement]:
    out = _as(ADMIN_DEFINER_ROLE, _s("drop create_tenant", f"DROP FUNCTION {CREATE_FN}"))
    out += _as(
        OWNER_ROLE,
        # forced RLS would hide every row from the owner, so the check lifts FORCE for the check only
        _s("look at the audit log without forced RLS", f"ALTER TABLE {AUDIT} NO FORCE ROW LEVEL SECURITY"),
        _s("refuse while audit records exist", _DOWNGRADE_GUARD),
        *[_s(f"revoke from the admin function: {table}", f"REVOKE {what} ON TABLE {table} FROM {ADMIN_DEFINER_ROLE}") for table, what in GRANTS if table != AUDIT],
        *[_s(f"drop admin policy on {table}", f"DROP POLICY {policy_name(table, c)} ON {table}") for table, c, _, _ in POLICIES if table != AUDIT],
        _s("drop the audit log", f"DROP TABLE {AUDIT}"),
        _s("admin definer: leave the data schema", f"REVOKE USAGE ON SCHEMA {SCHEMA_APP} FROM {ADMIN_DEFINER_ROLE}"),
    )  # fmt: skip
    out += _as(
        SEC_OWNER_ROLE,
        _s("admin definer: leave the claims function", f"REVOKE EXECUTE ON FUNCTION {CLAIMS} FROM {ADMIN_DEFINER_ROLE}"),
        _s("admin definer: leave the claims schema", f"REVOKE USAGE ON SCHEMA {SCHEMA_SEC} FROM {ADMIN_DEFINER_ROLE}"),
    )  # fmt: skip
    return out


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
