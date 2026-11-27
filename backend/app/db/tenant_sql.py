# ruff: noqa: S608 - every interpolation is a module constant, never input
"""Migration ``tc1_0001`` (DECISIONS S3b): the tenant context in SQL. Reviewed offline only.

Roles stay separate (DS-1): ``nexoro_sec_owner`` holds the signing keys and verifies signatures;
``nexoro_auth_definer`` reads the identity tables; neither gains the other's access.

- ``nexoro_sec.verified_tenant_claims()`` (owner ``nexoro_sec_owner``): verifies a ``tenant``
  context (signature, transaction id, expiry) and returns ``(user_id, tenant_id)``; no context or a
  ``principal`` context is "no tenant" (zero rows); anything else invalid raises ``42501``.
  Executable by ``nexoro_auth_definer`` only.
- ``nexoro_auth.confirm_tenant_member(user, tenant)`` (owner ``nexoro_auth_definer``): is the user
  active, the tenant active, and the membership active? It can read only the rows of the VERIFIED
  claims (three new ``SELECT`` policies for ``nexoro_auth_definer``), so a wrong argument is just
  ``false``. Executable by ``nexoro_sec_owner`` only.
- ``nexoro_sec.current_tenant_id()`` (owner ``nexoro_sec_owner``): the verified tenant after the
  re-check, NULL with no context, ``42501`` when the re-check fails. Executable by ``nexoro_app``
  (it appears in the policies of tenant tables).
- ``nexoro_sec.verified_principal()`` is replaced by its DS-1 text plus ONE change: a ``tenant``
  context is "no principal" (NULL) instead of an error. Both verifiers run in the policies of
  ``nexoro_auth_definer``, so each must treat the other kind as "not mine" instead of failing.
  Everything else about it is unchanged; rollback restores the DS-1 text.
"""

from typing import Final

from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import (
    APP_ROLE,
    AUTH_DEFINER_ROLE,
    OWNER_ROLE,
    SCHEMA_AUTH,
    SCHEMA_SEC,
    SEC_OWNER_ROLE,
)
from app.db.principal_sql import (
    _B64URL_ENCODE,
    _B64URL_TO_BYTEA,
    _KEYS,
    _KEYS_BOUNDARY_CHECK,
    _MEMBERSHIPS,
    _NOBODY,
    _STRICT_PARTS,
    _TENANTS,
    _USERS,
    _VERIFIED_PRINCIPAL_FN,
    _VERIFIER,
    EXTENSIONS_SCHEMA,
    _as,
    _s,
)
from app.db.principal_sql import REVISION as DS1_REVISION

REVISION: Final = "tc1_0001"
DOWN_REVISION: Final = DS1_REVISION

CLAIMS: Final = f"{SCHEMA_SEC}.verified_tenant_claims()"
CURRENT_TENANT: Final = f"{SCHEMA_SEC}.current_tenant_id()"
CONFIRM: Final = f"{SCHEMA_AUTH}.confirm_tenant_member(uuid, uuid)"

POLICY_USERS: Final = "tc1_tenant_reads_self"
POLICY_MEMBERSHIPS: Final = "tc1_tenant_reads_own_membership"
POLICY_TENANTS: Final = "tc1_tenant_reads_its_tenant"

_REJECT = "RAISE EXCEPTION 'tenant context rejected' USING ERRCODE = '42501';"

_PRINCIPAL_KIND_CHECK = (
    "  IF v_payload->>'kind' IS DISTINCT FROM 'principal' THEN\n"
    "    RAISE EXCEPTION 'principal context rejected' USING ERRCODE = '42501';\n"
    "  END IF;\n"
)
# DS-1 text with one change: a tenant context is "no principal".
if _VERIFIED_PRINCIPAL_FN.count(_PRINCIPAL_KIND_CHECK) != 1:
    raise ValueError("the DS-1 verifier no longer has the expected kind check")
_PRINCIPAL_FN_S3B = _VERIFIED_PRINCIPAL_FN.replace(
    "CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1
).replace(
    _PRINCIPAL_KIND_CHECK,
    "  IF v_payload->>'kind' = 'tenant' THEN\n    RETURN NULL;\n  END IF;\n"
    + _PRINCIPAL_KIND_CHECK,
)
_PRINCIPAL_FN_DS1 = _VERIFIED_PRINCIPAL_FN.replace(
    "CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1
)

_CLAIMS_FN = f"""CREATE FUNCTION {CLAIMS} RETURNS TABLE (user_id uuid, tenant_id uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
  v_token text;
  v_parts text[];
  v_raw bytea;
  v_payload jsonb;
  v_key bytea;
  v_given bytea;
  v_blind bytea;
  v_expires timestamptz;
  v_now timestamptz;
BEGIN
  v_token := pg_catalog.current_setting('app.ctx', true);
  IF v_token IS NULL OR v_token = '' THEN
    RETURN;
  END IF;
  v_parts := pg_catalog.string_to_array(v_token, '.');
  IF pg_catalog.array_length(v_parts, 1) IS DISTINCT FROM 3 OR v_parts[1] <> 'v1' THEN
    {_REJECT}
  END IF;
  {_STRICT_PARTS.replace("principal context rejected", "tenant context rejected")}
  v_raw := {_B64URL_TO_BYTEA.format(text="v_parts[2]")};
  IF {_B64URL_ENCODE.format(raw="v_raw")} IS DISTINCT FROM v_parts[2] THEN
    {_REJECT}
  END IF;
  v_payload := pg_catalog.convert_from(v_raw, 'UTF8')::jsonb;
  IF v_payload->>'kind' = 'principal' THEN
    RETURN;
  END IF;
  IF v_payload->>'kind' IS DISTINCT FROM 'tenant' THEN
    {_REJECT}
  END IF;
  SELECT k.secret INTO v_key FROM {_KEYS} AS k
    WHERE k.kid = v_payload->>'kid' AND k.status IN ('active', 'retiring');
  IF NOT FOUND THEN
    {_REJECT}
  END IF;
  v_given := {_B64URL_TO_BYTEA.format(text="v_parts[3]")};
  IF {_B64URL_ENCODE.format(raw="v_given")} IS DISTINCT FROM v_parts[3] THEN
    {_REJECT}
  END IF;
  v_blind := pg_catalog.uuid_send(pg_catalog.gen_random_uuid());
  IF {EXTENSIONS_SCHEMA}.hmac(
       {EXTENSIONS_SCHEMA}.hmac(pg_catalog.convert_to(v_parts[1] || '.' || v_parts[2], 'UTF8'),
                                v_key, 'sha256'), v_blind, 'sha256')
     IS DISTINCT FROM {EXTENSIONS_SCHEMA}.hmac(v_given, v_blind, 'sha256') THEN
    {_REJECT}
  END IF;
  IF (v_payload->>'txid')::bigint IS DISTINCT FROM pg_catalog.txid_current() THEN
    {_REJECT}
  END IF;
  v_expires := pg_catalog.to_timestamp((v_payload->>'exp')::double precision);
  v_now := pg_catalog.clock_timestamp();
  IF v_expires <= v_now OR v_expires > v_now + interval '60 seconds' THEN
    {_REJECT}
  END IF;
  RETURN QUERY SELECT (v_payload->>'user_id')::uuid, (v_payload->>'tenant_id')::uuid;
EXCEPTION
  WHEN OTHERS THEN
    {_REJECT}
END
$fn$"""

_CONFIRM_SIGNATURE = CONFIRM.replace("(uuid, uuid)", "(p_user_id uuid, p_tenant_id uuid)")
_CONFIRM_FN = f"""CREATE FUNCTION {_CONFIRM_SIGNATURE}
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
  RETURN EXISTS (
    SELECT 1 FROM {_MEMBERSHIPS} AS m
    JOIN {_TENANTS} AS t ON t.id = m.tenant_id
    JOIN {_USERS} AS u ON u.id = m.user_id
    WHERE m.user_id = p_user_id AND m.tenant_id = p_tenant_id
      AND m.status = 'active' AND t.status = 'active' AND u.is_active);
END
$fn$"""

_CURRENT_TENANT_FN = f"""CREATE FUNCTION {CURRENT_TENANT} RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
  v_user uuid;
  v_tenant uuid;
BEGIN
  SELECT c.user_id, c.tenant_id INTO v_user, v_tenant FROM {CLAIMS} AS c;
  IF NOT FOUND THEN
    RETURN NULL;
  END IF;
  IF NOT {CONFIRM.replace("(uuid, uuid)", "(v_user, v_tenant)")} THEN
    {_REJECT}
  END IF;
  RETURN v_tenant;
END
$fn$"""


def acl_check(function: str, may_execute: tuple[str, ...], owner: str) -> str:
    """Fail unless ONLY the owner and ``may_execute`` hold EXECUTE (asserted after the REVOKE, so a
    default privilege cannot widen it silently)."""
    allowed = ", ".join(f"'{role}'::pg_catalog.regrole" for role in (owner, *may_execute))
    return f"""DO $do$
BEGIN
  IF EXISTS (
       SELECT 1 FROM pg_catalog.pg_proc AS p
       CROSS JOIN LATERAL pg_catalog.aclexplode(p.proacl) AS a
       WHERE p.oid = '{function}'::pg_catalog.regprocedure AND a.grantee NOT IN ({allowed}))
     OR (SELECT p.proowner FROM pg_catalog.pg_proc AS p
         WHERE p.oid = '{function}'::pg_catalog.regprocedure) <> '{owner}'::pg_catalog.regrole THEN
    RAISE EXCEPTION 'S3b invariant: {function} is executable beyond its intended roles';
  END IF;
END
$do$"""


_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{_VERIFIER}') IS NULL
     OR pg_catalog.to_regclass('{_MEMBERSHIPS}') IS NULL THEN
    RAISE EXCEPTION 'S3b prerequisite: apply DS-1 (ds1_0001) first';
  END IF;
END
$do$"""


def _claim(column: str) -> str:
    return f"(SELECT c.{column} FROM {CLAIMS} AS c)"


def upgrade_statements() -> list[Statement]:
    out: list[Statement] = [_s("check prerequisites", _PREREQUISITES)]
    out += _as(
        SEC_OWNER_ROLE,
        _s("verified_principal: a tenant context is 'no principal'", _PRINCIPAL_FN_S3B),
        _s("verified_tenant_claims", _CLAIMS_FN),
        _s("claims: nobody by default", f"REVOKE ALL ON FUNCTION {CLAIMS} FROM {_NOBODY}"),
        _s(
            "claims: the identity reader only",
            f"GRANT EXECUTE ON FUNCTION {CLAIMS} TO {AUTH_DEFINER_ROLE}",
        ),
        _s("current_tenant_id", _CURRENT_TENANT_FN),
        _s(
            "current_tenant_id: nobody by default",
            f"REVOKE ALL ON FUNCTION {CURRENT_TENANT} FROM {_NOBODY}",
        ),
        _s(
            "current_tenant_id: the application role",
            f"GRANT EXECUTE ON FUNCTION {CURRENT_TENANT} TO {APP_ROLE}",
        ),
        # Needed only to CREATE the policies below; revoked by the same grantor further down.
        _s(
            "temporary: owner may reference the claims (schema)",
            f"GRANT USAGE ON SCHEMA {SCHEMA_SEC} TO {OWNER_ROLE}",
        ),
        _s(
            "temporary: owner may reference the claims (function)",
            f"GRANT EXECUTE ON FUNCTION {CLAIMS} TO {OWNER_ROLE}",
        ),
    )
    out += _as(
        OWNER_ROLE,
        _s(
            "policy: a tenant context sees only its user",
            f"CREATE POLICY {POLICY_USERS} ON {_USERS} AS PERMISSIVE FOR SELECT "
            f"TO {AUTH_DEFINER_ROLE} USING (id = {_claim('user_id')})",
        ),
        _s(
            "policy: a tenant context sees only its own membership",
            f"CREATE POLICY {POLICY_MEMBERSHIPS} ON {_MEMBERSHIPS} AS PERMISSIVE FOR SELECT "
            f"TO {AUTH_DEFINER_ROLE} USING (user_id = {_claim('user_id')} "
            f"AND tenant_id = {_claim('tenant_id')})",
        ),
        _s(
            "policy: a tenant context sees only its tenant",
            f"CREATE POLICY {POLICY_TENANTS} ON {_TENANTS} AS PERMISSIVE FOR SELECT "
            f"TO {AUTH_DEFINER_ROLE} USING (id = {_claim('tenant_id')})",
        ),
    )
    out += _as(
        SEC_OWNER_ROLE,
        _s(
            "revoke the temporary schema grant",
            f"REVOKE USAGE ON SCHEMA {SCHEMA_SEC} FROM {OWNER_ROLE}",
        ),
        _s(
            "revoke the temporary function grant",
            f"REVOKE EXECUTE ON FUNCTION {CLAIMS} FROM {OWNER_ROLE}",
        ),
        _s(
            "claims: owner and identity reader only (asserted)",
            acl_check(CLAIMS, (AUTH_DEFINER_ROLE,), SEC_OWNER_ROLE),
        ),
        _s(
            "current_tenant_id: owner and application only (asserted)",
            acl_check(CURRENT_TENANT, (APP_ROLE,), SEC_OWNER_ROLE),
        ),
        _s("signing keys: still only the owner (asserted)", _KEYS_BOUNDARY_CHECK),
    )
    out += _as(
        AUTH_DEFINER_ROLE,
        _s("confirm_tenant_member", _CONFIRM_FN),
        _s("confirm: nobody by default", f"REVOKE ALL ON FUNCTION {CONFIRM} FROM {_NOBODY}"),
        _s(
            "confirm: the key owner only",
            f"GRANT EXECUTE ON FUNCTION {CONFIRM} TO {SEC_OWNER_ROLE}",
        ),
        _s(
            "key owner may reach the auth schema",
            f"GRANT USAGE ON SCHEMA {SCHEMA_AUTH} TO {SEC_OWNER_ROLE}",
        ),
        _s(
            "confirm: owner and key owner only (asserted)",
            acl_check(CONFIRM, (SEC_OWNER_ROLE,), AUTH_DEFINER_ROLE),
        ),
    )
    return out


def downgrade_statements() -> list[Statement]:
    """Drops what upgrade created and restores the DS-1 verifier. Nothing is dropped with CASCADE:
    while a table policy still depends on ``current_tenant_id`` the rollback fails closed."""
    out: list[Statement] = _as(
        OWNER_ROLE,
        _s("drop the tenant policy on tenants", f"DROP POLICY {POLICY_TENANTS} ON {_TENANTS}"),
        _s(
            "drop the tenant policy on memberships",
            f"DROP POLICY {POLICY_MEMBERSHIPS} ON {_MEMBERSHIPS}",
        ),
        _s("drop the tenant policy on users", f"DROP POLICY {POLICY_USERS} ON {_USERS}"),
    )
    out += _as(
        SEC_OWNER_ROLE,
        _s("drop current_tenant_id", f"DROP FUNCTION {CURRENT_TENANT}"),
        _s("drop verified_tenant_claims", f"DROP FUNCTION {CLAIMS}"),
        _s("restore the DS-1 verified_principal", _PRINCIPAL_FN_DS1),
    )
    out += _as(
        AUTH_DEFINER_ROLE,
        _s("drop confirm_tenant_member", f"DROP FUNCTION {CONFIRM}"),
        _s(
            "revoke the auth schema from the key owner",
            f"REVOKE USAGE ON SCHEMA {SCHEMA_AUTH} FROM {SEC_OWNER_ROLE}",
        ),
    )
    return out


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
