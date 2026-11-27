# ruff: noqa: S608
# S608 (SQL built from strings) does not apply: every interpolated value is a module constant (a
# fixed role, schema, table or function name); nothing here is ever derived from input.
"""SQL of the DS-1 migration: secure principal lookup under row-level security.

Everything the first Alembic revision runs is rendered here as fixed text so it can be reviewed,
tested offline and reused by a live verification. No identifier or value comes from input.

Why this exists (DECISIONS S1 to S4, PHASE2_CONTRACT section 7, DS-1). ``nexoro_app`` is
``NOBYPASSRLS`` and ``users``, ``memberships`` and ``tenants`` are ``FORCE ROW LEVEL SECURITY``.
Without a tenant context they return nothing, and the tenant context needs the user and the tenant
first. The lookup that breaks the circle must therefore run under a different, narrow identity, and
must not become an oracle for arbitrary user ids.

Design (see ``app.db.principal_context`` for the token):

1. ``nexoro_auth_definer`` (NOLOGIN, NOBYPASSRLS, created by the bootstrap) owns three fixed-purpose
   ``SECURITY DEFINER`` functions in ``nexoro_auth``. It holds ``SELECT`` on exactly the columns the
   lookups return, and nothing else.
2. The identity tables carry read-only policies ``TO nexoro_auth_definer`` whose condition is the
   VERIFIED principal (``nexoro_sec.verified_principal()``), so even a mistake inside a function
   body cannot make the role see another user's rows.
3. ``nexoro_sec.verified_principal()`` (owned by ``nexoro_sec_owner``, the only reader of
   ``nexoro_sec.context_keys``) checks the HMAC-signed, transaction-bound context the backend sets.
   No context: NULL, so every lookup returns zero rows. A present but invalid context: SQLSTATE
   ``42501`` with a fixed message that names no check.
4. Each lookup function also requires its ``user_id`` argument to EQUAL the verified principal
   (``42501`` otherwise). Passing someone else's id, with a valid context for yourself, fails.
5. ``nexoro_app`` receives ``EXECUTE`` on the three functions and nothing on the tables; ``PUBLIC``,
   ``anon``, ``authenticated`` and ``service_role`` receive nothing.

Rollback (``downgrade_statements``) refuses to run while any identity table or signing key holds
data, and drops nothing with CASCADE.

Execution model (alembic/env.py, Stage 1.3 note): the migration runs as ``postgres`` and switches to
each owner with ``SET LOCAL ROLE``. Online migrations are still disabled; offline ``--sql`` works.

Verification status (``docs/DECISIONS.md`` S3a, V11 to V15): executed and tested against a local
PostgreSQL 17.12 (``tests/test_principal_live.py``); NOT yet run on Supabase, where the grant rights
on the ``extensions`` schema (V11), event triggers (V14) and the pooler (V15) are still open.
"""

from typing import Final

from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import (
    APP_ROLE,
    AUTH_DEFINER_ROLE,
    OWNER_ROLE,
    SCHEMA_APP,
    SCHEMA_AUTH,
    SCHEMA_SEC,
    SEC_OWNER_ROLE,
    SUPABASE_API_ROLES,
)

# Where Supabase installs pgcrypto (verified present in Stage 1.0; see DECISIONS V2).
EXTENSIONS_SCHEMA: Final = "extensions"
HMAC_SIGNATURE: Final = f"{EXTENSIONS_SCHEMA}.hmac(bytea, bytea, text)"

REVISION: Final = "ds1_0001"

_NOBODY: Final = ", ".join(("PUBLIC", *SUPABASE_API_ROLES))

_USERS: Final = f"{SCHEMA_APP}.users"
_TENANTS: Final = f"{SCHEMA_APP}.tenants"
_MEMBERSHIPS: Final = f"{SCHEMA_APP}.memberships"
_KEYS: Final = f"{SCHEMA_SEC}.context_keys"
_VERIFIER: Final = f"{SCHEMA_SEC}.verified_principal()"

FN_GET_USER: Final = f"{SCHEMA_AUTH}.get_active_user(uuid)"
FN_RESOLVE: Final = f"{SCHEMA_AUTH}.resolve_membership(uuid, uuid)"
FN_LIST: Final = f"{SCHEMA_AUTH}.list_active_memberships(uuid)"
LOOKUP_FUNCTIONS: Final = (FN_GET_USER, FN_RESOLVE, FN_LIST)

POLICY_USERS: Final = "ds1_principal_reads_self"
POLICY_MEMBERSHIPS: Final = "ds1_principal_reads_own_memberships"
POLICY_TENANTS: Final = "ds1_principal_reads_member_tenants"

# ``%`` is never used (psycopg placeholder), and a ``:name`` would be read as a bind parameter by
# SQLAlchemy's ``text()``. Casts use ``::`` only inside function bodies.

_B64URL_TO_BYTEA = (
    "pg_catalog.decode(pg_catalog.translate({text}, '-_', '+/') || pg_catalog.repeat('=', "
    "pg_catalog.mod(4 - pg_catalog.mod(pg_catalog.length({text}), 4), 4)), 'base64')"
)

# The canonical unpadded base64url form of a bytea. PostgreSQL's decode(.., 'base64') is lenient: it
# skips whitespace, accepts '+', '/' and '=' and ignores non-zero trailing bits, so one token could
# have many spellings. The verifier decodes, re-encodes with this expression and requires the exact
# text it was given back (chr(10): encode() wraps long output; no backslash may appear in this SQL).
_B64URL_ENCODE = (
    "pg_catalog.rtrim(pg_catalog.translate(pg_catalog.replace("
    "pg_catalog.encode({raw}, 'base64'), pg_catalog.chr(10), ''), '+/', '-_'), '=')"
)

# Only the unpadded base64url alphabet, and a length that base64 can have (4n+1 is impossible).
_STRICT_PARTS = """IF v_parts[2] !~ '^[A-Za-z0-9_-]+$' OR v_parts[3] !~ '^[A-Za-z0-9_-]+$'
     OR pg_catalog.mod(pg_catalog.length(v_parts[2]), 4) = 1
     OR pg_catalog.mod(pg_catalog.length(v_parts[3]), 4) = 1 THEN
    RAISE EXCEPTION 'principal context rejected' USING ERRCODE = '42501';
  END IF;"""

_VERIFIED_PRINCIPAL_FN = f"""CREATE FUNCTION {_VERIFIER} RETURNS uuid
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
    RETURN NULL;
  END IF;
  v_parts := pg_catalog.string_to_array(v_token, '.');
  IF pg_catalog.array_length(v_parts, 1) IS DISTINCT FROM 3 OR v_parts[1] <> 'v1' THEN
    RAISE EXCEPTION 'principal context rejected' USING ERRCODE = '42501';
  END IF;
  {_STRICT_PARTS}
  v_raw := {_B64URL_TO_BYTEA.format(text="v_parts[2]")};
  IF {_B64URL_ENCODE.format(raw="v_raw")} IS DISTINCT FROM v_parts[2] THEN
    RAISE EXCEPTION 'principal context rejected' USING ERRCODE = '42501';
  END IF;
  v_payload := pg_catalog.convert_from(v_raw, 'UTF8')::jsonb;
  IF v_payload->>'kind' IS DISTINCT FROM 'principal' THEN
    RAISE EXCEPTION 'principal context rejected' USING ERRCODE = '42501';
  END IF;
  SELECT k.secret INTO v_key FROM {_KEYS} AS k
    WHERE k.kid = v_payload->>'kid' AND k.status IN ('active', 'retiring');
  IF NOT FOUND THEN
    RAISE EXCEPTION 'principal context rejected' USING ERRCODE = '42501';
  END IF;
  v_given := {_B64URL_TO_BYTEA.format(text="v_parts[3]")};
  IF {_B64URL_ENCODE.format(raw="v_given")} IS DISTINCT FROM v_parts[3] THEN
    RAISE EXCEPTION 'principal context rejected' USING ERRCODE = '42501';
  END IF;
  v_blind := pg_catalog.uuid_send(pg_catalog.gen_random_uuid());
  IF {EXTENSIONS_SCHEMA}.hmac(
       {EXTENSIONS_SCHEMA}.hmac(pg_catalog.convert_to(v_parts[1] || '.' || v_parts[2], 'UTF8'),
                                v_key, 'sha256'), v_blind, 'sha256')
     IS DISTINCT FROM {EXTENSIONS_SCHEMA}.hmac(v_given, v_blind, 'sha256') THEN
    RAISE EXCEPTION 'principal context rejected' USING ERRCODE = '42501';
  END IF;
  IF (v_payload->>'txid')::bigint IS DISTINCT FROM pg_catalog.txid_current() THEN
    RAISE EXCEPTION 'principal context rejected' USING ERRCODE = '42501';
  END IF;
  v_expires := pg_catalog.to_timestamp((v_payload->>'exp')::double precision);
  v_now := pg_catalog.clock_timestamp();
  IF v_expires <= v_now OR v_expires > v_now + interval '60 seconds' THEN
    RAISE EXCEPTION 'principal context rejected' USING ERRCODE = '42501';
  END IF;
  RETURN (v_payload->>'user_id')::uuid;
EXCEPTION
  WHEN OTHERS THEN
    RAISE EXCEPTION 'principal context rejected' USING ERRCODE = '42501';
END
$fn$"""


def _lookup_function(signature: str, returns: str, query: str) -> str:
    """One lookup function. The shape is identical for all three, on purpose."""
    return f"""CREATE FUNCTION {signature} RETURNS TABLE ({returns})
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
  v_principal uuid;
BEGIN
  v_principal := {_VERIFIER};
  IF v_principal IS NULL THEN
    RETURN;
  END IF;
  IF p_user_id IS DISTINCT FROM v_principal THEN
    RAISE EXCEPTION 'principal context rejected' USING ERRCODE = '42501';
  END IF;
  RETURN QUERY {query};
END
$fn$"""


def _fn(name: str, args: str) -> str:
    return f"{SCHEMA_AUTH}.{name}({args})"


_GET_USER_FN = _lookup_function(
    _fn("get_active_user", "p_user_id uuid"),
    "user_id uuid, is_active boolean, is_platform_admin boolean",
    f"SELECT u.id, u.is_active, u.is_platform_admin FROM {_USERS} AS u "
    "WHERE u.id = p_user_id AND u.is_active",
)

_RESOLVE_FN = _lookup_function(
    _fn("resolve_membership", "p_user_id uuid, p_tenant_id uuid"),
    "tenant_id uuid, role text",
    f"SELECT m.tenant_id, m.role FROM {_MEMBERSHIPS} AS m "
    f"JOIN {_TENANTS} AS t ON t.id = m.tenant_id "
    f"JOIN {_USERS} AS u ON u.id = m.user_id "
    "WHERE m.user_id = p_user_id AND m.tenant_id = p_tenant_id "
    "AND m.status = 'active' AND t.status = 'active' AND u.is_active",
)

_LIST_FN = _lookup_function(
    _fn("list_active_memberships", "p_user_id uuid"),
    "tenant_id uuid, role text",
    f"SELECT m.tenant_id, m.role FROM {_MEMBERSHIPS} AS m "
    f"JOIN {_TENANTS} AS t ON t.id = m.tenant_id "
    f"JOIN {_USERS} AS u ON u.id = m.user_id "
    "WHERE m.user_id = p_user_id AND m.status = 'active' AND t.status = 'active' "
    "AND u.is_active ORDER BY m.tenant_id",
)

_PREREQUISITES = f"""DO $do$
BEGIN
  IF NOT pg_catalog.has_schema_privilege('{AUTH_DEFINER_ROLE}', '{SCHEMA_APP}', 'USAGE')
     OR NOT pg_catalog.has_schema_privilege('{AUTH_DEFINER_ROLE}', '{SCHEMA_SEC}', 'USAGE') THEN
    RAISE EXCEPTION 'DS-1 prerequisite: apply the amended bootstrap first (no USAGE)';
  END IF;
  IF pg_catalog.to_regprocedure('{HMAC_SIGNATURE}') IS NULL THEN
    RAISE EXCEPTION 'DS-1 prerequisite: pgcrypto hmac is missing in {EXTENSIONS_SCHEMA}';
  END IF;
END
$do$"""

# A GRANT by a role that holds a privilege WITHOUT grant option only raises a WARNING ("no
# privileges were granted") and carries on. Checking the EFFECTIVE privilege afterwards turns that
# silent case into a clear failure, whether the access comes from the grant or from PUBLIC.
_HMAC_ACCESS_CHECK = f"""DO $do$
BEGIN
  IF NOT pg_catalog.has_schema_privilege('{SEC_OWNER_ROLE}', '{EXTENSIONS_SCHEMA}', 'USAGE')
     OR NOT pg_catalog.has_function_privilege(
          '{SEC_OWNER_ROLE}', '{HMAC_SIGNATURE}', 'EXECUTE') THEN
    RAISE EXCEPTION 'DS-1 prerequisite: {SEC_OWNER_ROLE} cannot use pgcrypto hmac';
  END IF;
END
$do$"""

# The signing keys are readable by their owner (``nexoro_sec_owner``: the SECURITY DEFINER verifier
# and the key loader) and by NOBODY else: no table or column privilege for any other role, PUBLIC
# included (aclexplode grantee 0). Asserted after the REVOKE so that a Supabase default privilege
# cannot widen the access silently.
_KEYS_BOUNDARY_CHECK = f"""DO $do$
BEGIN
  IF EXISTS (
       SELECT 1 FROM pg_catalog.pg_class AS c
       CROSS JOIN LATERAL pg_catalog.aclexplode(c.relacl) AS a
       WHERE c.oid = '{_KEYS}'::pg_catalog.regclass AND a.grantee <> c.relowner)
     OR EXISTS (
       SELECT 1 FROM pg_catalog.pg_attribute AS t
       WHERE t.attrelid = '{_KEYS}'::pg_catalog.regclass AND t.attacl IS NOT NULL)
     OR (SELECT c.relowner FROM pg_catalog.pg_class AS c
         WHERE c.oid = '{_KEYS}'::pg_catalog.regclass)
        <> '{SEC_OWNER_ROLE}'::pg_catalog.regrole THEN
    RAISE EXCEPTION 'DS-1 invariant: {_KEYS} must be reachable by {SEC_OWNER_ROLE} only';
  END IF;
END
$do$"""

# The verifier may be executed by its owner and the lookup role only (checked after the temporary
# grant to the table owner is revoked again).
_VERIFIER_ACL_CHECK = f"""DO $do$
BEGIN
  IF EXISTS (
       SELECT 1 FROM pg_catalog.pg_proc AS p
       CROSS JOIN LATERAL pg_catalog.aclexplode(p.proacl) AS a
       WHERE p.oid = '{_VERIFIER}'::pg_catalog.regprocedure
         AND a.grantee <> p.proowner
         AND a.grantee <> '{AUTH_DEFINER_ROLE}'::pg_catalog.regrole)
     OR (SELECT p.proowner FROM pg_catalog.pg_proc AS p
         WHERE p.oid = '{_VERIFIER}'::pg_catalog.regprocedure)
        <> '{SEC_OWNER_ROLE}'::pg_catalog.regrole THEN
    RAISE EXCEPTION 'DS-1 invariant: {_VERIFIER} must be executable by {AUTH_DEFINER_ROLE} only';
  END IF;
END
$do$"""

_NO_DATA_IDENTITY = f"""DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM {_USERS}) OR EXISTS (SELECT 1 FROM {_TENANTS})
     OR EXISTS (SELECT 1 FROM {_MEMBERSHIPS}) THEN
    RAISE EXCEPTION 'DS-1 rollback refused: the identity tables contain data';
  END IF;
END
$do$"""

_NO_DATA_KEYS = f"""DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM {_KEYS}) THEN
    RAISE EXCEPTION 'DS-1 rollback refused: signing keys are loaded; remove them first';
  END IF;
END
$do$"""


def _as(role: str, *statements: Statement) -> list[Statement]:
    return [
        Statement(f"act as {role}", f"SET LOCAL ROLE {role}"),
        *statements,
        Statement("back to the migration role", "RESET ROLE"),
    ]


def _s(label: str, sql: str) -> Statement:
    return Statement(label, sql)


def upgrade_statements() -> list[Statement]:
    """Statements of the upgrade, in order, inside the migration's single transaction."""
    out: list[Statement] = [
        _s("check prerequisites", _PREREQUISITES),
        _s(
            f"{SEC_OWNER_ROLE} may use pgcrypto hmac (schema)",
            f"GRANT USAGE ON SCHEMA {EXTENSIONS_SCHEMA} TO {SEC_OWNER_ROLE}",
        ),
        _s(
            f"{SEC_OWNER_ROLE} may use pgcrypto hmac (function)",
            f"GRANT EXECUTE ON FUNCTION {HMAC_SIGNATURE} TO {SEC_OWNER_ROLE}",
        ),
        _s("verify the effective pgcrypto access", _HMAC_ACCESS_CHECK),
    ]
    out += _as(
        SEC_OWNER_ROLE,
        _s(
            "signing keys table",
            f"CREATE TABLE {_KEYS} (\n"
            "  kid text PRIMARY KEY CONSTRAINT context_keys_kid_check "
            "CHECK (kid ~ '^[A-Za-z0-9._-]{1,64}$'),\n"
            "  secret bytea NOT NULL CONSTRAINT context_keys_secret_check "
            "CHECK (pg_catalog.octet_length(secret) >= 32),\n"
            "  status text NOT NULL CONSTRAINT context_keys_status_check "
            "CHECK (status IN ('active', 'retiring', 'revoked')),\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now()\n"
            ")",
        ),
        _s("signing keys: nobody else", f"REVOKE ALL ON TABLE {_KEYS} FROM {_NOBODY}"),
        _s("signing keys: only the owner (asserted)", _KEYS_BOUNDARY_CHECK),
        _s("principal verifier", _VERIFIED_PRINCIPAL_FN),
        _s("verifier: nobody by default", f"REVOKE ALL ON FUNCTION {_VERIFIER} FROM {_NOBODY}"),
        _s(
            "verifier: the lookup role only",
            f"GRANT EXECUTE ON FUNCTION {_VERIFIER} TO {AUTH_DEFINER_ROLE}",
        ),
        # Needed only to CREATE the policies below (name resolution and expression checks run as
        # the table owner). Revoked again by the same grantor before the transaction ends.
        _s(
            "temporary: owner may reference the verifier (schema)",
            f"GRANT USAGE ON SCHEMA {SCHEMA_SEC} TO {OWNER_ROLE}",
        ),
        _s(
            "temporary: owner may reference the verifier (function)",
            f"GRANT EXECUTE ON FUNCTION {_VERIFIER} TO {OWNER_ROLE}",
        ),
    )
    out += _as(
        OWNER_ROLE,
        _s(
            "users",
            f"CREATE TABLE {_USERS} (\n"
            "  id uuid PRIMARY KEY,\n"
            "  is_active boolean NOT NULL DEFAULT true,\n"
            "  is_platform_admin boolean NOT NULL DEFAULT false,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now()\n"
            ")",
        ),
        _s(
            "tenants",
            f"CREATE TABLE {_TENANTS} (\n"
            "  id uuid PRIMARY KEY,\n"
            "  status text NOT NULL DEFAULT 'active' CONSTRAINT tenants_status_check "
            "CHECK (status IN ('active', 'suspended')),\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now()\n"
            ")",
        ),
        _s(
            "memberships",
            f"CREATE TABLE {_MEMBERSHIPS} (\n"
            f"  user_id uuid NOT NULL REFERENCES {_USERS} (id),\n"
            f"  tenant_id uuid NOT NULL REFERENCES {_TENANTS} (id),\n"
            "  role text NOT NULL CONSTRAINT memberships_role_check "
            "CHECK (role IN ('owner', 'member', 'viewer')),\n"
            "  status text NOT NULL CONSTRAINT memberships_status_check "
            "CHECK (status IN ('active', 'pending', 'suspended', 'revoked')),\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  PRIMARY KEY (user_id, tenant_id)\n"
            ")",
        ),
        *[
            _s(f"enable RLS on {table}", f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
            for table in (_USERS, _TENANTS, _MEMBERSHIPS)
        ],
        *[
            _s(f"force RLS on {table}", f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
            for table in (_USERS, _TENANTS, _MEMBERSHIPS)
        ],
        _s(
            "identity tables: nobody by default",
            f"REVOKE ALL ON TABLE {_USERS}, {_TENANTS}, {_MEMBERSHIPS} FROM {_NOBODY}",
        ),
        _s(
            "lookup role reads only the columns it returns (users)",
            f"GRANT SELECT (id, is_active, is_platform_admin) ON {_USERS} TO {AUTH_DEFINER_ROLE}",
        ),
        _s(
            "lookup role reads only the columns it returns (tenants)",
            f"GRANT SELECT (id, status) ON {_TENANTS} TO {AUTH_DEFINER_ROLE}",
        ),
        _s(
            "lookup role reads only the columns it returns (memberships)",
            f"GRANT SELECT (user_id, tenant_id, role, status) ON {_MEMBERSHIPS} "
            f"TO {AUTH_DEFINER_ROLE}",
        ),
        _s(
            "policy: a principal sees only itself",
            f"CREATE POLICY {POLICY_USERS} ON {_USERS} AS PERMISSIVE FOR SELECT "
            f"TO {AUTH_DEFINER_ROLE} USING (id = (SELECT {_VERIFIER}))",
        ),
        _s(
            "policy: a principal sees only its own memberships",
            f"CREATE POLICY {POLICY_MEMBERSHIPS} ON {_MEMBERSHIPS} AS PERMISSIVE FOR SELECT "
            f"TO {AUTH_DEFINER_ROLE} USING (user_id = (SELECT {_VERIFIER}))",
        ),
        _s(
            "policy: a principal sees only the tenants it belongs to",
            f"CREATE POLICY {POLICY_TENANTS} ON {_TENANTS} AS PERMISSIVE FOR SELECT "
            f"TO {AUTH_DEFINER_ROLE} USING (id IN (SELECT m.tenant_id FROM {_MEMBERSHIPS} AS m "
            f"WHERE m.user_id = (SELECT {_VERIFIER})))",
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
            f"REVOKE EXECUTE ON FUNCTION {_VERIFIER} FROM {OWNER_ROLE}",
        ),
        _s("verifier: owner and lookup role only (asserted)", _VERIFIER_ACL_CHECK),
    )
    lookups = (
        _s("lookup: get_active_user", _GET_USER_FN),
        _s("lookup: resolve_membership", _RESOLVE_FN),
        _s("lookup: list_active_memberships", _LIST_FN),
    )
    execute = []
    for signature in LOOKUP_FUNCTIONS:
        execute.append(
            _s(
                f"{signature}: nobody by default",
                f"REVOKE ALL ON FUNCTION {signature} FROM {_NOBODY}",
            )
        )
        execute.append(
            _s(
                f"{signature}: the application role",
                f"GRANT EXECUTE ON FUNCTION {signature} TO {APP_ROLE}",
            )
        )
    out += _as(AUTH_DEFINER_ROLE, *lookups, *execute)
    return out


def downgrade_statements() -> list[Statement]:
    """Statements of the rollback. It refuses while any identity table or signing key has data."""
    out: list[Statement] = _as(
        OWNER_ROLE,
        # FORCE makes even the owner see no rows, so the emptiness check needs it off first. The
        # whole rollback is one transaction: a refusal restores FORCE together with everything else.
        *[
            _s(
                f"allow the owner to count {table}",
                f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY",
            )
            for table in (_USERS, _TENANTS, _MEMBERSHIPS)
        ],
        _s("refuse if identity data exists", _NO_DATA_IDENTITY),
        # The tenants policy reads memberships, and memberships has a foreign key to tenants: no
        # table order works while the policy exists (found by the live test), so drop it first.
        _s("drop the tenants policy", f"DROP POLICY {POLICY_TENANTS} ON {_TENANTS}"),
        _s("drop the memberships policy", f"DROP POLICY {POLICY_MEMBERSHIPS} ON {_MEMBERSHIPS}"),
        _s("drop the users policy", f"DROP POLICY {POLICY_USERS} ON {_USERS}"),
        _s("drop memberships", f"DROP TABLE {_MEMBERSHIPS}"),
        _s("drop tenants", f"DROP TABLE {_TENANTS}"),
        _s("drop users", f"DROP TABLE {_USERS}"),
    )
    out += _as(
        AUTH_DEFINER_ROLE,
        *[_s(f"drop {signature}", f"DROP FUNCTION {signature}") for signature in LOOKUP_FUNCTIONS],
    )
    out += _as(
        SEC_OWNER_ROLE,
        _s("refuse if signing keys exist", _NO_DATA_KEYS),
        _s("drop the principal verifier", f"DROP FUNCTION {_VERIFIER}"),
        _s("drop the signing keys table", f"DROP TABLE {_KEYS}"),
    )
    out += [
        _s(
            f"{SEC_OWNER_ROLE} no longer uses pgcrypto hmac (function)",
            f"REVOKE EXECUTE ON FUNCTION {HMAC_SIGNATURE} FROM {SEC_OWNER_ROLE}",
        ),
        _s(
            f"{SEC_OWNER_ROLE} no longer uses pgcrypto hmac (schema)",
            f"REVOKE USAGE ON SCHEMA {EXTENSIONS_SCHEMA} FROM {SEC_OWNER_ROLE}",
        ),
    ]
    return out


def _assert_safe_text() -> None:
    for statement in (*upgrade_statements(), *downgrade_statements()):
        if any(ch in statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
            raise ValueError(f"unsafe character in migration SQL: {statement.label}")


_assert_safe_text()
