# ruff: noqa: S608 - every interpolation is a module constant, never input
"""Migration ``sk1_0001``: ``nexoro.skills``, ``nexoro.skill_versions``, ``nexoro.agent_skills``.
Reviewed offline only.

Same isolation as ``nexoro.agents`` (DECISIONS S1, S3b): forced RLS, policies for ``nexoro_app``
only comparing ``tenant_id`` with ``nexoro_sec.current_tenant_id()``, exact column-level grants,
nothing for PUBLIC or the API roles, and the boundary asserted inside the migration.

Tenant ownership is also a database constraint, whatever the application does. Every table carries
``tenant_id`` and the foreign keys are composite, so a row can only point at a row of its own
tenant: a version belongs to ``(skill_id, tenant_id)``; an assignment joins ``(agent_id,
tenant_id)`` and ``(skill_id, version, tenant_id)``.

Grants are what the behaviour needs and no more:

- ``skills``: SELECT; INSERT on 6 columns; UPDATE on name, description, enabled, latest_version,
  updated_at (never the id or the tenant). No DELETE.
- ``skill_versions``: SELECT and INSERT only. NO UPDATE and NO DELETE: a published version is
  immutable, enforced here and not only in Python.
- ``agent_skills``: SELECT, INSERT and DELETE (removing an assignment). No UPDATE: to change the
  pinned version, remove the assignment and assign again.
"""

from typing import Final

from app.agents.sql import REVISION as PREVIOUS_REVISION
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE, SCHEMA_APP, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _NOBODY, _as, _s
from app.db.tenant_sql import CURRENT_TENANT, acl_check

REVISION: Final = "sk1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

SKILLS: Final = f"{SCHEMA_APP}.skills"
VERSIONS: Final = f"{SCHEMA_APP}.skill_versions"
ASSIGNMENTS: Final = f"{SCHEMA_APP}.agent_skills"
_TENANTS: Final = f"{SCHEMA_APP}.tenants"
_AGENTS: Final = f"{SCHEMA_APP}.agents"

_SKILL_INSERT = ("id", "tenant_id", "name", "description", "enabled", "latest_version")
_SKILL_UPDATE = ("name", "description", "enabled", "latest_version", "updated_at")
_VERSION_INSERT = (
    "skill_id",
    "tenant_id",
    "version",
    "instructions",
    "required_tools",
    "input_schema",
    "output_schema",
)
_ASSIGNMENT_INSERT = ("tenant_id", "agent_id", "skill_id", "version")

_TENANT_OF_CONTEXT = f"tenant_id = (SELECT {CURRENT_TENANT})"


def _member(columns: tuple[str, ...]) -> str:
    """Is the column one of ``columns``? An empty list must be plain FALSE: ``IN (NULL)`` is NULL,
    and ``false IS DISTINCT FROM NULL`` is true, which made every no-UPDATE (or no-INSERT) table
    fail its own privilege assertion on a real PostgreSQL."""
    return "t.attname IN (" + ", ".join(f"'{c}'" for c in columns) + ")" if columns else "FALSE"


def _boundary_check(
    table: str, insert: tuple[str, ...], update: tuple[str, ...], *, delete: bool, tag: str = "sk1"
) -> str:
    """Fail unless ``nexoro_app`` holds EXACTLY: table SELECT, DELETE only if ``delete``, INSERT and
    UPDATE on exactly the named columns, and nothing else; and nobody but owner and app holds
    anything. (Column privileges are compared per column, in both directions.)"""

    def mismatch(privilege: str, columns: tuple[str, ...]) -> str:
        return (
            "EXISTS (SELECT 1 FROM pg_catalog.pg_attribute AS t "
            f"WHERE t.attrelid = '{table}'::pg_catalog.regclass AND t.attnum > 0 "
            "AND NOT t.attisdropped AND "
            f"pg_catalog.has_column_privilege('{APP_ROLE}', t.attrelid, t.attnum, '{privilege}') "
            f"IS DISTINCT FROM ({_member(columns)}))"
        )

    return f"""DO $do$
BEGIN
  IF EXISTS (
       SELECT 1 FROM pg_catalog.pg_class AS c
       CROSS JOIN LATERAL pg_catalog.aclexplode(c.relacl) AS a
       WHERE c.oid = '{table}'::pg_catalog.regclass
         AND a.grantee <> c.relowner AND a.grantee <> '{APP_ROLE}'::pg_catalog.regrole)
     OR NOT pg_catalog.has_table_privilege('{APP_ROLE}', '{table}', 'SELECT')
     OR pg_catalog.has_table_privilege('{APP_ROLE}', '{table}', 'DELETE')
        IS DISTINCT FROM {str(delete).upper()}
     OR pg_catalog.has_table_privilege('{APP_ROLE}', '{table}', 'TRUNCATE')
     OR pg_catalog.has_table_privilege('{APP_ROLE}', '{table}', 'REFERENCES')
     OR pg_catalog.has_table_privilege('{APP_ROLE}', '{table}', 'TRIGGER')
     OR pg_catalog.has_table_privilege('{APP_ROLE}', '{table}', 'INSERT')
     OR pg_catalog.has_table_privilege('{APP_ROLE}', '{table}', 'UPDATE')
     OR {mismatch("INSERT", insert)}
     OR {mismatch("UPDATE", update)} THEN
    RAISE EXCEPTION '{tag} invariant: {table} privileges differ from the intended ones';
  END IF;
END
$do$"""


_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{CURRENT_TENANT}') IS NULL
     OR pg_catalog.to_regclass('{_AGENTS}') IS NULL THEN
    RAISE EXCEPTION 'sk1 prerequisite: apply ag1_0001 first';
  END IF;
END
$do$"""


def _no_data(*tables: str) -> list[Statement]:
    """Refuse to drop tables that hold data. Forced RLS would hide every row from the owner (no
    policy), so the check lifts FORCE for the check only: it is re-created with the table, and the
    whole rollback is one transaction, so a refusal leaves everything as it was."""
    checks = " OR ".join(f"EXISTS (SELECT 1 FROM {t})" for t in tables)
    out: list[Statement] = []
    for table in tables:
        out.append(
            _s(
                f"look at {table} without forced RLS",
                f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY",
            )
        )
    out.append(
        _s(
            "refuse to drop tables that hold data",
            f"DO $do$\nBEGIN\n  IF {checks} THEN\n"
            "    RAISE EXCEPTION 'sk1 rollback refused: skills data exists';\n  END IF;\nEND\n$do$",
        )
    )
    return out


def _protect(table: str) -> list[Statement]:
    return [
        _s(f"{table}: enable RLS", f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"),
        _s(f"{table}: force RLS", f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"),
        _s(f"{table}: nobody by default", f"REVOKE ALL ON TABLE {table} FROM {_NOBODY}"),
    ]


def _policy(table: str, name: str, command: str) -> Statement:
    clause = {
        "SELECT": f"USING ({_TENANT_OF_CONTEXT})",
        "DELETE": f"USING ({_TENANT_OF_CONTEXT})",
        "INSERT": f"WITH CHECK ({_TENANT_OF_CONTEXT})",
        "UPDATE": f"USING ({_TENANT_OF_CONTEXT}) WITH CHECK ({_TENANT_OF_CONTEXT})",
    }[command]
    return _s(
        f"{table}: policy {command}",
        f"CREATE POLICY {name} ON {table} AS PERMISSIVE FOR {command} TO {APP_ROLE} {clause}",
    )


def _grants(
    table: str, insert: tuple[str, ...], update: tuple[str, ...], delete: bool
) -> list[Statement]:
    out = [_s(f"{table}: grant select", f"GRANT SELECT ON TABLE {table} TO {APP_ROLE}")]
    out.append(
        _s(
            f"{table}: grant insert (named columns)",
            f"GRANT INSERT ({', '.join(insert)}) ON TABLE {table} TO {APP_ROLE}",
        )
    )
    if update:
        out.append(
            _s(
                f"{table}: grant update (named columns)",
                f"GRANT UPDATE ({', '.join(update)}) ON TABLE {table} TO {APP_ROLE}",
            )
        )
    if delete:
        out.append(_s(f"{table}: grant delete", f"GRANT DELETE ON TABLE {table} TO {APP_ROLE}"))
    return out


# (table, policy-name prefix, commands) in creation order
POLICIES: Final = {
    SKILLS: ("sk1_skills", ("SELECT", "INSERT", "UPDATE")),
    VERSIONS: ("sk1_versions", ("SELECT", "INSERT")),
    ASSIGNMENTS: ("sk1_assignments", ("SELECT", "INSERT", "DELETE")),
}


def policy_name(table: str, command: str) -> str:
    return f"{POLICIES[table][0]}_{command.lower()}"


def upgrade_statements() -> list[Statement]:
    out: list[Statement] = [_s("check prerequisites", _PREREQUISITES)]
    out += _as(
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
    tables: list[Statement] = [
        _s(
            "skills",
            f"CREATE TABLE {SKILLS} (\n"
            "  id uuid PRIMARY KEY,\n"
            f"  tenant_id uuid NOT NULL REFERENCES {_TENANTS} (id),\n"
            "  name text NOT NULL CONSTRAINT skills_name_check "
            "CHECK (pg_catalog.char_length(name) BETWEEN 1 AND 100),\n"
            "  description text NOT NULL DEFAULT '' CONSTRAINT skills_description_check "
            "CHECK (pg_catalog.char_length(description) <= 1000),\n"
            "  enabled boolean NOT NULL DEFAULT true,\n"
            "  latest_version integer NOT NULL DEFAULT 1 CONSTRAINT skills_latest_version_check "
            "CHECK (latest_version >= 1),\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT skills_id_tenant_key UNIQUE (id, tenant_id)\n"
            ")",
        ),
        _s("skills: index", f"CREATE INDEX skills_tenant_idx ON {SKILLS} (tenant_id)"),
        *_protect(SKILLS),
        *(_policy(SKILLS, policy_name(SKILLS, c), c) for c in POLICIES[SKILLS][1]),
        *_grants(SKILLS, _SKILL_INSERT, _SKILL_UPDATE, delete=False),
        _s(
            "skills: privileges as intended (asserted)",
            _boundary_check(SKILLS, _SKILL_INSERT, _SKILL_UPDATE, delete=False),
        ),
        _s(
            "skill versions",
            f"CREATE TABLE {VERSIONS} (\n"
            "  skill_id uuid NOT NULL,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  version integer NOT NULL CONSTRAINT skill_versions_version_check "
            "CHECK (version >= 1),\n"
            "  instructions text NOT NULL CONSTRAINT skill_versions_instructions_check "
            "CHECK (pg_catalog.char_length(instructions) BETWEEN 1 AND 8000),\n"
            "  required_tools jsonb NOT NULL DEFAULT '[]' CONSTRAINT skill_versions_tools_check "
            "CHECK (pg_catalog.jsonb_typeof(required_tools) = 'array' "
            "AND pg_catalog.jsonb_array_length(required_tools) <= 20),\n"
            "  input_schema jsonb NOT NULL CONSTRAINT skill_versions_input_check "
            "CHECK (pg_catalog.jsonb_typeof(input_schema) = 'object' "
            "AND pg_catalog.octet_length(CAST(input_schema AS text)) <= 20000),\n"
            "  output_schema jsonb NOT NULL CONSTRAINT skill_versions_output_check "
            "CHECK (pg_catalog.jsonb_typeof(output_schema) = 'object' "
            "AND pg_catalog.octet_length(CAST(output_schema AS text)) <= 20000),\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  PRIMARY KEY (skill_id, version),\n"
            "  CONSTRAINT skill_versions_skill_fk FOREIGN KEY (skill_id, tenant_id) "
            f"REFERENCES {SKILLS} (id, tenant_id),\n"
            "  CONSTRAINT skill_versions_tenant_key UNIQUE (skill_id, version, tenant_id)\n"
            ")",
        ),
        *_protect(VERSIONS),
        *(_policy(VERSIONS, policy_name(VERSIONS, c), c) for c in POLICIES[VERSIONS][1]),
        *_grants(VERSIONS, _VERSION_INSERT, (), delete=False),
        _s(
            "versions: privileges as intended (asserted)",
            _boundary_check(VERSIONS, _VERSION_INSERT, (), delete=False),
        ),
        _s(
            "agent skills",
            f"CREATE TABLE {ASSIGNMENTS} (\n"
            "  tenant_id uuid NOT NULL,\n"
            "  agent_id uuid NOT NULL,\n"
            "  skill_id uuid NOT NULL,\n"
            "  version integer NOT NULL,\n"
            "  assigned_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  PRIMARY KEY (agent_id, skill_id),\n"
            "  CONSTRAINT agent_skills_agent_fk FOREIGN KEY (agent_id, tenant_id) "
            f"REFERENCES {_AGENTS} (id, tenant_id),\n"
            "  CONSTRAINT agent_skills_version_fk FOREIGN KEY (skill_id, version, tenant_id) "
            f"REFERENCES {VERSIONS} (skill_id, version, tenant_id)\n"
            ")",
        ),
        _s(
            "agent skills: index",
            f"CREATE INDEX agent_skills_tenant_skill_idx ON {ASSIGNMENTS} (tenant_id, skill_id)",
        ),
        *_protect(ASSIGNMENTS),
        *(_policy(ASSIGNMENTS, policy_name(ASSIGNMENTS, c), c) for c in POLICIES[ASSIGNMENTS][1]),
        *_grants(ASSIGNMENTS, _ASSIGNMENT_INSERT, (), delete=True),
        _s(
            "assignments: privileges as intended (asserted)",
            _boundary_check(ASSIGNMENTS, _ASSIGNMENT_INSERT, (), delete=True),
        ),
    ]
    out += _as(OWNER_ROLE, *tables)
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
    """Newest dependent first. Refuses while any of the three tables holds data."""
    return _as(
        OWNER_ROLE,
        *_no_data(ASSIGNMENTS, VERSIONS, SKILLS),
        _s("drop agent skills", f"DROP TABLE {ASSIGNMENTS}"),
        _s("drop skill versions", f"DROP TABLE {VERSIONS}"),
        _s("drop skills", f"DROP TABLE {SKILLS}"),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
