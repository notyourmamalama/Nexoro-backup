# ruff: noqa: S608 - every interpolation is a module constant, never input
"""Migration ``ag1_0001``: the tenant-scoped ``nexoro.agents`` table. Reviewed offline only.

Isolation, in three layers (DECISIONS S1, S3, S3b):

1. Row-level security is enabled and FORCED. The only policies are for ``nexoro_app`` and compare
   ``tenant_id`` with ``nexoro_sec.current_tenant_id()``, the tenant of the verified, re-checked
   signed context: no context means no rows and no writes, an invalid one raises ``42501``.
2. ``nexoro_app`` gets exactly SELECT, INSERT and UPDATE, no DELETE: INSERT on the columns the
   application sets (the timestamps default), UPDATE on the four editable columns plus
   ``updated_at``, so ``id`` and ``tenant_id`` can never be changed. Nothing for PUBLIC, ``anon``,
   ``authenticated`` or ``service_role``.
3. The ``(id, tenant_id)`` unique key is the target of later composite foreign keys (S1.4), so a
   child row can never point at another tenant's agent.
"""

from typing import Final

from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE, SCHEMA_APP, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _NOBODY, _as, _s
from app.db.tenant_sql import CURRENT_TENANT, acl_check
from app.db.tenant_sql import REVISION as PREVIOUS_REVISION

REVISION: Final = "ag1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

TABLE: Final = f"{SCHEMA_APP}.agents"
_TENANTS: Final = f"{SCHEMA_APP}.tenants"
POLICY_SELECT: Final = "ag1_tenant_reads_its_agents"
POLICY_INSERT: Final = "ag1_tenant_creates_its_agents"
POLICY_UPDATE: Final = "ag1_tenant_updates_its_agents"
INSERT_COLUMNS: Final = ("id", "tenant_id", "name", "description", "instructions", "enabled")
UPDATE_COLUMNS: Final = ("name", "description", "instructions", "enabled", "updated_at")

_EDITABLE = ", ".join(f"'{c}'" for c in sorted({*INSERT_COLUMNS, *UPDATE_COLUMNS}))
_TENANT_OF_CONTEXT = f"tenant_id = (SELECT {CURRENT_TENANT})"

_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{CURRENT_TENANT}') IS NULL THEN
    RAISE EXCEPTION 'ag1 prerequisite: apply tc1_0001 first';
  END IF;
END
$do$"""

# The application role holds exactly SELECT, INSERT and UPDATE on this table, nobody else holds
# anything but the owner, and no column grant reaches beyond the two lists above.
_TABLE_BOUNDARY_CHECK = f"""DO $do$
BEGIN
  IF EXISTS (
       SELECT 1 FROM pg_catalog.pg_class AS c
       CROSS JOIN LATERAL pg_catalog.aclexplode(c.relacl) AS a
       WHERE c.oid = '{TABLE}'::pg_catalog.regclass
         AND a.grantee <> c.relowner AND a.grantee <> '{APP_ROLE}'::pg_catalog.regrole)
     OR pg_catalog.has_table_privilege('{APP_ROLE}', '{TABLE}', 'DELETE')
     OR pg_catalog.has_table_privilege('{APP_ROLE}', '{TABLE}', 'TRUNCATE')
     OR pg_catalog.has_table_privilege('{APP_ROLE}', '{TABLE}', 'REFERENCES')
     OR pg_catalog.has_table_privilege('{APP_ROLE}', '{TABLE}', 'TRIGGER')
     OR NOT pg_catalog.has_table_privilege('{APP_ROLE}', '{TABLE}', 'SELECT')
     OR pg_catalog.has_table_privilege('{APP_ROLE}', '{TABLE}', 'INSERT')
     OR pg_catalog.has_table_privilege('{APP_ROLE}', '{TABLE}', 'UPDATE')
     OR EXISTS (
       SELECT 1 FROM pg_catalog.pg_attribute AS t
       WHERE t.attrelid = '{TABLE}'::pg_catalog.regclass AND t.attacl IS NOT NULL
         AND t.attname NOT IN ({_EDITABLE})) THEN
    RAISE EXCEPTION 'ag1 invariant: {TABLE} privileges are wider than intended';
  END IF;
END
$do$"""

_NO_DATA = f"""DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM {TABLE}) THEN
    RAISE EXCEPTION 'ag1 rollback refused: agents contain data';
  END IF;
END
$do$"""


def upgrade_statements() -> list[Statement]:
    out: list[Statement] = [_s("check prerequisites", _PREREQUISITES)]
    out += _as(
        SEC_OWNER_ROLE,
        # Needed only to CREATE the policies; revoked again by the same grantor below.
        _s(
            "temporary: owner may reference the tenant (schema)",
            f"GRANT USAGE ON SCHEMA {SCHEMA_SEC} TO {OWNER_ROLE}",
        ),
        _s(
            "temporary: owner may reference the tenant (function)",
            f"GRANT EXECUTE ON FUNCTION {CURRENT_TENANT} TO {OWNER_ROLE}",
        ),
    )
    out += _as(
        OWNER_ROLE,
        _s(
            "agents",
            f"CREATE TABLE {TABLE} (\n"
            "  id uuid PRIMARY KEY,\n"
            f"  tenant_id uuid NOT NULL REFERENCES {_TENANTS} (id),\n"
            "  name text NOT NULL CONSTRAINT agents_name_check "
            "CHECK (pg_catalog.char_length(name) BETWEEN 1 AND 100),\n"
            "  description text NOT NULL DEFAULT '' CONSTRAINT agents_description_check "
            "CHECK (pg_catalog.char_length(description) <= 1000),\n"
            "  instructions text NOT NULL CONSTRAINT agents_instructions_check "
            "CHECK (pg_catalog.char_length(instructions) BETWEEN 1 AND 8000),\n"
            "  enabled boolean NOT NULL DEFAULT true,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT agents_id_tenant_key UNIQUE (id, tenant_id)\n"
            ")",
        ),
        _s(
            "index for the per-tenant list",
            f"CREATE INDEX agents_tenant_idx ON {TABLE} (tenant_id)",
        ),
        _s("enable RLS", f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY"),
        _s("force RLS", f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY"),
        _s("nobody by default", f"REVOKE ALL ON TABLE {TABLE} FROM {_NOBODY}"),
        _s(
            "policy: read the tenant's own agents",
            f"CREATE POLICY {POLICY_SELECT} ON {TABLE} AS PERMISSIVE FOR SELECT TO {APP_ROLE} "
            f"USING ({_TENANT_OF_CONTEXT})",
        ),
        _s(
            "policy: create agents only in the tenant",
            f"CREATE POLICY {POLICY_INSERT} ON {TABLE} AS PERMISSIVE FOR INSERT TO {APP_ROLE} "
            f"WITH CHECK ({_TENANT_OF_CONTEXT})",
        ),
        _s(
            "policy: update the tenant's own agents, and keep them there",
            f"CREATE POLICY {POLICY_UPDATE} ON {TABLE} AS PERMISSIVE FOR UPDATE TO {APP_ROLE} "
            f"USING ({_TENANT_OF_CONTEXT}) WITH CHECK ({_TENANT_OF_CONTEXT})",
        ),
        _s("grant: select", f"GRANT SELECT ON TABLE {TABLE} TO {APP_ROLE}"),
        _s(
            "grant: insert (named columns)",
            f"GRANT INSERT ({', '.join(INSERT_COLUMNS)}) ON TABLE {TABLE} TO {APP_ROLE}",
        ),
        _s(
            "grant: update (named columns)",
            f"GRANT UPDATE ({', '.join(UPDATE_COLUMNS)}) ON TABLE {TABLE} TO {APP_ROLE}",
        ),
        _s("privileges are exactly as intended (asserted)", _TABLE_BOUNDARY_CHECK),
    )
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


def downgrade_statements() -> list[Statement]:
    # As the owner, with FORCE lifted for the check only: forced RLS hides every row from the owner
    # (no owner policy), which would make the data check vacuous. One transaction: a refusal
    # leaves FORCE in place.
    return _as(
        OWNER_ROLE,
        _s("look at agents without forced RLS", f"ALTER TABLE {TABLE} NO FORCE ROW LEVEL SECURITY"),
        _s("refuse to drop agents that hold data", _NO_DATA),
        _s("drop agents (its policies go with it)", f"DROP TABLE {TABLE}"),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
