# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``bg2_0001``: the platform token counters stop being a table the application role can write.

Defect closed (found 2026-11-26): ``nexoro_app`` held ``SELECT``, ``INSERT`` and ``UPDATE`` on
``nexoro.platform_counters`` and the table has no RLS (two aggregate numbers, no tenant data), so
anyone holding only the ``nexoro_app`` password could read the counters and overwrite them with NO
signed context: exhaust or reset the platform-wide token limit of every tenant.

Design (bound to the reservation rows, DS-1 / S3b style: roles stay separate, each layer checks one thing):

- ``nexoro_app`` loses EVERY privilege on ``platform_counters``. Nothing but the owner reaches it.
- Rows of ``token_reservations`` with ``platform = true`` can no longer be written by ``nexoro_app``
  directly: its INSERT and UPDATE policies now also require ``NOT platform``. It still READS them
  (replay by key, sums). Ordinary (tenant and agent budget) reservations are unchanged.
- Layer 1, ``nexoro_sec.platform_*`` (owner ``nexoro_sec_owner``, EXECUTE ``nexoro_app``): refuses
  with ``42501`` unless ``nexoro_sec.current_tenant_id()`` returns a verified tenant (signature,
  transaction, expiry, active membership), checks argument bounds, then calls layer 2 with the
  VERIFIED tenant. The caller can never name a tenant.
- Layer 2, ``nexoro.platform_*_impl`` (owner ``nexoro_owner``, EXECUTE ``nexoro_sec_owner`` only):
  the only code that moves a counter, and always in the same statement flow as the platform
  reservation row it belongs to: reserve inserts the row and holds ITS tokens; settle, late commit
  and recovery read the stored row and apply ITS tokens and actual tokens. No function sets an
  absolute value. The owner has its own policies on platform rows only (``platform`` = true), so
  forced RLS gives owner-run code no access to any other reservation or tenant table.

Counters therefore equal the sum of the platform reservation rows by construction. Not claimed: this
does not stop SQL injected INSIDE one authorized tenant from reserving within that tenant's own
limits (the documented S3 limit); the platform limit itself is still supplied by the caller.

The downgrade restores the bg1 grants and policies and keeps all data."""

from typing import Final

from app.connectors.lifecycle_sql import REVISION as PREVIOUS_REVISION
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE, SCHEMA_APP, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _NOBODY, _as, _s
from app.db.tenant_sql import CURRENT_TENANT, acl_check
from app.skills.sql import _TENANT_OF_CONTEXT, _grants
from app.usage.budget_sql import (
    COUNTER_COLUMNS,
    COUNTERS,
    MAX_LIMIT,
    RESERVATIONS,
    policy_name,
)

REVISION: Final = "bg2_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

# Largest values the application layer accepts (``app.usage.budgets``); the database repeats them.
MAX_RESERVATION_TOKENS: Final = 10**9
MAX_TTL_SECONDS: Final = 3600

PUBLIC_RESERVE: Final = f"{SCHEMA_SEC}.platform_reserve"
PUBLIC_SETTLE: Final = f"{SCHEMA_SEC}.platform_settle"
PUBLIC_LATE_COMMIT: Final = f"{SCHEMA_SEC}.platform_late_commit"
PUBLIC_RECOVER: Final = f"{SCHEMA_SEC}.platform_recover"
PUBLIC_READ: Final = f"{SCHEMA_SEC}.platform_read"
IMPL_RESERVE: Final = f"{SCHEMA_APP}.platform_reserve_impl"
IMPL_SETTLE: Final = f"{SCHEMA_APP}.platform_settle_impl"
IMPL_LATE_COMMIT: Final = f"{SCHEMA_APP}.platform_late_commit_impl"
IMPL_RECOVER: Final = f"{SCHEMA_APP}.platform_recover_impl"
IMPL_READ: Final = f"{SCHEMA_APP}.platform_read_impl"

# signature (for ACL statements) per function
PUBLIC_SIGNATURES: Final = {
    PUBLIC_RESERVE: "(uuid, text, uuid, uuid, uuid, integer, integer, bigint, bigint, integer)",
    PUBLIC_SETTLE: "(text, text, bigint, text)",
    PUBLIC_LATE_COMMIT: "(text, bigint)",
    PUBLIC_RECOVER: "()",
    PUBLIC_READ: "()",
}
IMPL_SIGNATURES: Final = {
    IMPL_RESERVE: "(uuid, uuid, text, uuid, uuid, uuid, integer, integer, bigint, bigint, integer)",
    IMPL_SETTLE: "(uuid, text, text, bigint, text)",
    IMPL_LATE_COMMIT: "(uuid, text, bigint)",
    IMPL_RECOVER: "(uuid)",
    IMPL_READ: "()",
}

_ROW_COLUMNS: Final = (
    "id, tenant_id, idempotency_key, task_id, agent_id, tokens, actual_tokens, status, platform, "
    "created_at, expires_at, settled_at, release_reason"
)
_ROW_TABLE: Final = (
    "TABLE (id uuid, tenant_id uuid, idempotency_key text, task_id uuid, agent_id uuid, "
    "tokens bigint, actual_tokens bigint, status text, platform boolean, created_at timestamptz, "
    "expires_at timestamptz, settled_at timestamptz, release_reason text)"
)
_RETURNING_R: Final = ", ".join(f"r.{c}" for c in _ROW_COLUMNS.split(", "))
_SELECT_V: Final = ", ".join(f"v.{c}" for c in _ROW_COLUMNS.split(", "))

_REJECT_CONTEXT = "RAISE EXCEPTION 'tenant context required' USING ERRCODE = '42501';"
_REJECT_ARGUMENT = "RAISE EXCEPTION 'invalid platform budget argument' USING ERRCODE = '22023';"
_HEAD = "LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp"

_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{CURRENT_TENANT}') IS NULL
     OR pg_catalog.to_regclass('{COUNTERS}') IS NULL
     OR pg_catalog.to_regclass('{RESERVATIONS}') IS NULL THEN
    RAISE EXCEPTION 'bg2 prerequisite: apply bg1_0001 and cm1_0001 first';
  END IF;
END
$do$"""

# --------------------------------------------------------------------------- layer 2 (owner)

_RESERVE_IMPL = f"""CREATE FUNCTION {IMPL_RESERVE}(p_tenant uuid, p_id uuid, p_key text, p_task uuid, p_agent uuid, p_step uuid, p_attempt integer, p_turn integer, p_tokens bigint, p_limit bigint, p_ttl integer)
RETURNS {_ROW_TABLE}
{_HEAD} AS $fn$
#variable_conflict use_column
BEGIN
  UPDATE {COUNTERS} AS pc SET reserved_tokens = pc.reserved_tokens + p_tokens
    WHERE pc.used_tokens + pc.reserved_tokens + p_tokens <= p_limit;
  IF NOT FOUND THEN
    INSERT INTO {COUNTERS} (reserved_tokens, used_tokens) VALUES (0, 0) ON CONFLICT DO NOTHING;
    UPDATE {COUNTERS} AS pc SET reserved_tokens = pc.reserved_tokens + p_tokens
      WHERE pc.used_tokens + pc.reserved_tokens + p_tokens <= p_limit;
    IF NOT FOUND THEN
      RETURN;
    END IF;
  END IF;
  RETURN QUERY WITH ins AS (
    INSERT INTO {RESERVATIONS} AS r (id, tenant_id, idempotency_key, task_id, agent_id, step_id, attempt, turn, tokens, platform, expires_at)
    VALUES (p_id, p_tenant, p_key, p_task, p_agent, p_step, p_attempt, p_turn, p_tokens, true,
            pg_catalog.now() + (p_ttl * INTERVAL '1 second'))
    RETURNING {_RETURNING_R})
  SELECT {", ".join(f"ins.{c}" for c in _ROW_COLUMNS.split(", "))} FROM ins;
END
$fn$"""

_SETTLE_IMPL = f"""CREATE FUNCTION {IMPL_SETTLE}(p_tenant uuid, p_key text, p_status text, p_actual bigint, p_reason text)
RETURNS {_ROW_TABLE}
{_HEAD} AS $fn$
#variable_conflict use_column
DECLARE
  v record;
BEGIN
  UPDATE {RESERVATIONS} AS r SET status = p_status, actual_tokens = p_actual,
         settled_at = pg_catalog.now(), release_reason = p_reason
    WHERE r.tenant_id = p_tenant AND r.idempotency_key = p_key AND r.status = 'reserved' AND r.platform
    RETURNING r.* INTO v;
  IF NOT FOUND THEN
    RETURN;
  END IF;
  UPDATE {COUNTERS} AS pc SET reserved_tokens = GREATEST(pc.reserved_tokens - v.tokens, 0),
         used_tokens = pc.used_tokens + COALESCE(v.actual_tokens, 0);
  RETURN QUERY SELECT {_SELECT_V};
END
$fn$"""

_LATE_COMMIT_IMPL = f"""CREATE FUNCTION {IMPL_LATE_COMMIT}(p_tenant uuid, p_key text, p_actual bigint)
RETURNS {_ROW_TABLE}
{_HEAD} AS $fn$
#variable_conflict use_column
DECLARE
  v record;
BEGIN
  UPDATE {RESERVATIONS} AS r SET status = 'committed', actual_tokens = p_actual, settled_at = pg_catalog.now()
    WHERE r.tenant_id = p_tenant AND r.idempotency_key = p_key AND r.status = 'released'
      AND r.release_reason = 'abandoned' AND r.platform
    RETURNING r.* INTO v;
  IF NOT FOUND THEN
    RETURN;
  END IF;
  UPDATE {COUNTERS} AS pc SET used_tokens = pc.used_tokens + p_actual;
  RETURN QUERY SELECT {_SELECT_V};
END
$fn$"""

_RECOVER_IMPL = f"""CREATE FUNCTION {IMPL_RECOVER}(p_tenant uuid)
RETURNS integer
{_HEAD} AS $fn$
#variable_conflict use_column
DECLARE
  v_count integer;
  v_tokens bigint;
BEGIN
  WITH due AS (
    SELECT d.id FROM {RESERVATIONS} AS d
      WHERE d.tenant_id = p_tenant AND d.status = 'reserved' AND d.platform
        AND d.expires_at <= pg_catalog.now()
      ORDER BY d.id FOR UPDATE SKIP LOCKED),
  rel AS (
    UPDATE {RESERVATIONS} AS r SET status = 'released', settled_at = pg_catalog.now(),
           release_reason = 'abandoned'
      FROM due WHERE r.id = due.id AND r.tenant_id = p_tenant
      RETURNING r.tokens)
  SELECT pg_catalog.count(*), COALESCE(pg_catalog.sum(rel.tokens), 0) INTO v_count, v_tokens FROM rel;
  IF v_tokens > 0 THEN
    UPDATE {COUNTERS} AS pc SET reserved_tokens = GREATEST(pc.reserved_tokens - v_tokens, 0);
  END IF;
  RETURN v_count;
END
$fn$"""

_READ_IMPL = f"""CREATE FUNCTION {IMPL_READ}()
RETURNS TABLE (reserved_tokens bigint, used_tokens bigint)
{_HEAD} AS $fn$
#variable_conflict use_column
BEGIN
  RETURN QUERY SELECT pc.reserved_tokens, pc.used_tokens FROM {COUNTERS} AS pc;
  IF NOT FOUND THEN
    RETURN QUERY SELECT 0::bigint, 0::bigint;
  END IF;
END
$fn$"""

# --------------------------------------------------------------------------- layer 1 (sec owner)

_TENANT_STEP = f"""  v_tenant := {CURRENT_TENANT};
  IF v_tenant IS NULL THEN
    {_REJECT_CONTEXT}
  END IF;"""

_RESERVE_PUBLIC = f"""CREATE FUNCTION {PUBLIC_RESERVE}(p_id uuid, p_key text, p_task uuid, p_agent uuid, p_step uuid, p_attempt integer, p_turn integer, p_tokens bigint, p_limit bigint, p_ttl integer)
RETURNS {_ROW_TABLE}
{_HEAD} AS $fn$
DECLARE
  v_tenant uuid;
BEGIN
{_TENANT_STEP}
  IF p_id IS NULL OR p_key IS NULL OR p_task IS NULL OR p_agent IS NULL OR p_step IS NULL
     OR p_tokens IS NULL OR p_tokens NOT BETWEEN 1 AND {MAX_RESERVATION_TOKENS}
     OR p_limit IS NULL OR p_limit NOT BETWEEN 1 AND {MAX_LIMIT}
     OR p_ttl IS NULL OR p_ttl NOT BETWEEN 1 AND {MAX_TTL_SECONDS}
     OR p_attempt IS NULL OR p_attempt < 1 OR p_turn IS NULL OR p_turn < 0 THEN
    {_REJECT_ARGUMENT}
  END IF;
  RETURN QUERY SELECT * FROM {IMPL_RESERVE}(v_tenant, p_id, p_key, p_task, p_agent, p_step, p_attempt, p_turn, p_tokens, p_limit, p_ttl);
END
$fn$"""

_SETTLE_PUBLIC = f"""CREATE FUNCTION {PUBLIC_SETTLE}(p_key text, p_status text, p_actual bigint, p_reason text)
RETURNS {_ROW_TABLE}
{_HEAD} AS $fn$
DECLARE
  v_tenant uuid;
BEGIN
{_TENANT_STEP}
  IF p_key IS NULL OR pg_catalog.char_length(p_key) NOT BETWEEN 1 AND 200
     OR p_status IS NULL OR p_status NOT IN ('committed', 'released')
     OR (p_status = 'committed' AND (p_actual IS NULL OR p_actual NOT BETWEEN 0 AND {MAX_LIMIT}))
     OR (p_status = 'released' AND p_actual IS NOT NULL)
     OR (p_reason IS NOT NULL AND pg_catalog.char_length(p_reason) NOT BETWEEN 1 AND 100) THEN
    {_REJECT_ARGUMENT}
  END IF;
  RETURN QUERY SELECT * FROM {IMPL_SETTLE}(v_tenant, p_key, p_status, p_actual, p_reason);
END
$fn$"""

_LATE_COMMIT_PUBLIC = f"""CREATE FUNCTION {PUBLIC_LATE_COMMIT}(p_key text, p_actual bigint)
RETURNS {_ROW_TABLE}
{_HEAD} AS $fn$
DECLARE
  v_tenant uuid;
BEGIN
{_TENANT_STEP}
  IF p_key IS NULL OR pg_catalog.char_length(p_key) NOT BETWEEN 1 AND 200
     OR p_actual IS NULL OR p_actual NOT BETWEEN 0 AND {MAX_LIMIT} THEN
    {_REJECT_ARGUMENT}
  END IF;
  RETURN QUERY SELECT * FROM {IMPL_LATE_COMMIT}(v_tenant, p_key, p_actual);
END
$fn$"""

_RECOVER_PUBLIC = f"""CREATE FUNCTION {PUBLIC_RECOVER}()
RETURNS integer
{_HEAD} AS $fn$
DECLARE
  v_tenant uuid;
BEGIN
{_TENANT_STEP}
  RETURN {IMPL_RECOVER}(v_tenant);
END
$fn$"""

_READ_PUBLIC = f"""CREATE FUNCTION {PUBLIC_READ}()
RETURNS TABLE (reserved_tokens bigint, used_tokens bigint)
{_HEAD} AS $fn$
DECLARE
  v_tenant uuid;
BEGIN
{_TENANT_STEP}
  RETURN QUERY SELECT * FROM {IMPL_READ}();
END
$fn$"""

_NO_APP_ACCESS = f"""DO $do$
BEGIN
  IF pg_catalog.has_table_privilege('{APP_ROLE}', '{COUNTERS}', 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER')
     OR pg_catalog.has_any_column_privilege('{APP_ROLE}', '{COUNTERS}', 'SELECT, INSERT, UPDATE, REFERENCES') THEN
    RAISE EXCEPTION 'bg2 invariant: the application role still has access to the platform counters';
  END IF;
  IF EXISTS (
       SELECT 1 FROM pg_catalog.pg_class AS c
       CROSS JOIN LATERAL pg_catalog.aclexplode(c.relacl) AS a
       WHERE c.oid = '{COUNTERS}'::pg_catalog.regclass AND a.grantee <> c.relowner) THEN
    RAISE EXCEPTION 'bg2 invariant: the platform counters are granted to a role other than the owner';
  END IF;
END
$do$"""

_POLICY_INSERT = policy_name(RESERVATIONS, "INSERT")
_POLICY_UPDATE = policy_name(RESERVATIONS, "UPDATE")
OWNER_POLICIES: Final = {
    "bg2_platform_select": f"CREATE POLICY bg2_platform_select ON {RESERVATIONS} AS PERMISSIVE FOR SELECT TO {OWNER_ROLE} USING (platform)",
    "bg2_platform_insert": f"CREATE POLICY bg2_platform_insert ON {RESERVATIONS} AS PERMISSIVE FOR INSERT TO {OWNER_ROLE} WITH CHECK (platform)",
    "bg2_platform_update": f"CREATE POLICY bg2_platform_update ON {RESERVATIONS} AS PERMISSIVE FOR UPDATE TO {OWNER_ROLE} USING (platform) WITH CHECK (platform)",
}


def _function_acl(
    name: str, signature: str, may_execute: str, owner: str, label: str
) -> list[Statement]:
    function = f"{name}{signature}"
    return [
        _s(f"{label}: nobody by default", f"REVOKE ALL ON FUNCTION {function} FROM {_NOBODY}"),
        _s(f"{label}: the one caller", f"GRANT EXECUTE ON FUNCTION {function} TO {may_execute}"),
        _s(
            f"{label}: owner and caller only (asserted)", acl_check(function, (may_execute,), owner)
        ),
    ]


def _temporary_reference(*statements: Statement) -> list[Statement]:
    """The owner may reference ``current_tenant_id`` only while a policy using it is created."""
    out = _as(
        SEC_OWNER_ROLE,
        _s(
            "temporary: owner may reference the tenant (schema)",
            f"GRANT USAGE ON SCHEMA {SCHEMA_SEC} TO {OWNER_ROLE}",
        ),
        _s(
            "temporary: owner may reference the tenant (function)",
            f"GRANT EXECUTE ON FUNCTION {CURRENT_TENANT} TO {OWNER_ROLE}",
        ),
    )
    out += _as(OWNER_ROLE, *statements)
    out += _as(
        SEC_OWNER_ROLE,
        _s(
            "revoke the temporary schema grant",
            f"REVOKE USAGE ON SCHEMA {SCHEMA_SEC} FROM {OWNER_ROLE}",
        ),
        _s(
            "revoke the temporary function grant",
            f"REVOKE EXECUTE ON FUNCTION {CURRENT_TENANT} FROM {OWNER_ROLE}",
        ),
        _s(
            "current_tenant_id: owner and application only (asserted)",
            acl_check(CURRENT_TENANT, (APP_ROLE,), SEC_OWNER_ROLE),
        ),
    )
    return out


def upgrade_statements() -> list[Statement]:
    out: list[Statement] = [_s("check prerequisites", _PREREQUISITES)]
    out += _temporary_reference(
        _s(
            "reservations: the application role no longer inserts platform rows",
            f"ALTER POLICY {_POLICY_INSERT} ON {RESERVATIONS} WITH CHECK ({_TENANT_OF_CONTEXT} AND NOT platform)",
        ),
        _s(
            "reservations: the application role no longer updates platform rows",
            f"ALTER POLICY {_POLICY_UPDATE} ON {RESERVATIONS} USING ({_TENANT_OF_CONTEXT} AND NOT platform) WITH CHECK ({_TENANT_OF_CONTEXT} AND NOT platform)",
        ),
    )
    out += _as(
        OWNER_ROLE,
        *(_s(f"owner policy {name}", sql) for name, sql in OWNER_POLICIES.items()),
        _s(
            "platform counters: the application role loses every privilege",
            f"REVOKE ALL ON TABLE {COUNTERS} FROM {APP_ROLE}",
        ),
        _s("platform counters: no application access (asserted)", _NO_APP_ACCESS),
        _s("platform_reserve_impl", _RESERVE_IMPL),
        _s("platform_settle_impl", _SETTLE_IMPL),
        _s("platform_late_commit_impl", _LATE_COMMIT_IMPL),
        _s("platform_recover_impl", _RECOVER_IMPL),
        _s("platform_read_impl", _READ_IMPL),
        _s(
            "the key owner may reach the application schema (functions only)",
            f"GRANT USAGE ON SCHEMA {SCHEMA_APP} TO {SEC_OWNER_ROLE}",
        ),
        *[
            s
            for name, signature in IMPL_SIGNATURES.items()
            for s in _function_acl(name, signature, SEC_OWNER_ROLE, OWNER_ROLE, name)
        ],
    )
    out += _as(
        SEC_OWNER_ROLE,
        _s("platform_reserve", _RESERVE_PUBLIC),
        _s("platform_settle", _SETTLE_PUBLIC),
        _s("platform_late_commit", _LATE_COMMIT_PUBLIC),
        _s("platform_recover", _RECOVER_PUBLIC),
        _s("platform_read", _READ_PUBLIC),
        *[
            s
            for name, signature in PUBLIC_SIGNATURES.items()
            for s in _function_acl(name, signature, APP_ROLE, SEC_OWNER_ROLE, name)
        ],
    )
    return out


def downgrade_statements() -> list[Statement]:
    """Removes the functions and owner policies and gives back the bg1 grants and policies."""
    out = _as(
        SEC_OWNER_ROLE,
        *[
            _s(f"drop {name}", f"DROP FUNCTION {name}{signature}")
            for name, signature in PUBLIC_SIGNATURES.items()
        ],
    )
    out += _as(
        OWNER_ROLE,
        *[
            _s(f"drop {name}", f"DROP FUNCTION {name}{signature}")
            for name, signature in IMPL_SIGNATURES.items()
        ],
        _s(
            "the key owner no longer reaches the application schema",
            f"REVOKE USAGE ON SCHEMA {SCHEMA_APP} FROM {SEC_OWNER_ROLE}",
        ),
        *[
            _s(f"drop owner policy {name}", f"DROP POLICY {name} ON {RESERVATIONS}")
            for name in OWNER_POLICIES
        ],
        *_grants(COUNTERS, COUNTER_COLUMNS, COUNTER_COLUMNS, delete=False),
    )
    out += _temporary_reference(
        _s(
            "reservations: restore the bg1 insert policy",
            f"ALTER POLICY {_POLICY_INSERT} ON {RESERVATIONS} WITH CHECK ({_TENANT_OF_CONTEXT})",
        ),
        _s(
            "reservations: restore the bg1 update policy",
            f"ALTER POLICY {_POLICY_UPDATE} ON {RESERVATIONS} USING ({_TENANT_OF_CONTEXT}) WITH CHECK ({_TENANT_OF_CONTEXT})",
        ),
    )
    return out


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
