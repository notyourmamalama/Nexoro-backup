# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``av1_0001``: immutable agent versions and the pin on tasks. Reviewed offline only;
NOT applied.

- ``agent_versions``: one row per version of an agent's execution configuration (its instructions;
  the agent has no model or provider setting yet). INSERT only: ``nexoro_app`` has no UPDATE and no
  DELETE, so a version can never change after it exists (the same protection as ``skill_versions``).
- ``agent_publications``: an append-only record of which version was published when. The current
  version is the newest row. Publishing never touches a version and the history is the audit trail;
  ``agents`` itself is not altered.
- ``tasks.agent_version``: the version the task was pinned to when it got its agent. A composite
  foreign key ``(agent_id, agent_version, tenant_id)`` makes a pin to another tenant's or an unknown
  version impossible; the pin may exist only with an agent. Rows that existed before have no pin and
  are refused by the runner (no silent fallback). The column is insertable and, because assigning a
  task re-pins it, updatable in the same statement as ``agent_id``.

The upgrade re-asserts the complete ``nexoro_app`` privileges on ``tasks`` (the previous lists plus
the new column), so a drift in either direction fails the migration.
"""

from typing import Final

from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE, SCHEMA_APP, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.db.tenant_sql import CURRENT_TENANT, acl_check
from app.knowledge.sql import REVISION as PREVIOUS_REVISION
from app.skills.sql import _boundary_check, _grants, _no_data, _policy, _protect
from app.tasks.approval_sql import _TASK_UPDATE_WITH_ATTEMPTS
from app.tasks.scope_sql import _INSERT as _TASK_INSERT_WITH_SCOPE
from app.tasks.sql import TASKS

REVISION: Final = "av1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

VERSIONS: Final = f"{SCHEMA_APP}.agent_versions"
PUBLICATIONS: Final = f"{SCHEMA_APP}.agent_publications"
_AGENTS: Final = f"{SCHEMA_APP}.agents"

_VERSION_INSERT = ("agent_id", "tenant_id", "version", "instructions", "created_by")
_PUBLICATION_INSERT = ("tenant_id", "agent_id", "version", "published_by")
_TASK_INSERT = (*_TASK_INSERT_WITH_SCOPE, "agent_version")
_TASK_UPDATE = (*_TASK_UPDATE_WITH_ATTEMPTS, "agent_version")

POLICIES: Final = {
    VERSIONS: ("av1_versions", ("SELECT", "INSERT")),
    PUBLICATIONS: ("av1_publications", ("SELECT", "INSERT")),
}

_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{CURRENT_TENANT}') IS NULL
     OR pg_catalog.to_regclass('{TASKS}') IS NULL
     OR pg_catalog.to_regclass('{SCHEMA_APP}.knowledge_sources') IS NULL THEN
    RAISE EXCEPTION 'av1 prerequisite: apply kn1_0001 first';
  END IF;
END
$do$"""


def policy_name(table: str, command: str) -> str:
    return f"{POLICIES[table][0]}_{command.lower()}"


def _tenant_policies(table: str) -> list[Statement]:
    return [_policy(table, policy_name(table, c), c) for c in POLICIES[table][1]]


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
    out += _as(
        OWNER_ROLE,
        _s(
            "agent versions (immutable)",
            f"CREATE TABLE {VERSIONS} (\n"
            "  agent_id uuid NOT NULL,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  version integer NOT NULL CONSTRAINT agent_versions_version_check CHECK (version >= 1),\n"
            "  instructions text NOT NULL CONSTRAINT agent_versions_instructions_check "
            "CHECK (pg_catalog.char_length(instructions) BETWEEN 1 AND 8000),\n"
            "  created_by uuid NOT NULL,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  PRIMARY KEY (agent_id, version),\n"
            "  CONSTRAINT agent_versions_agent_fk FOREIGN KEY (agent_id, tenant_id) "
            f"REFERENCES {_AGENTS} (id, tenant_id),\n"
            "  CONSTRAINT agent_versions_tenant_key UNIQUE (agent_id, version, tenant_id)\n"
            ")",
        ),
        *_protect(VERSIONS),
        *_tenant_policies(VERSIONS),
        *_grants(VERSIONS, _VERSION_INSERT, (), delete=False),
        _s(
            "agent versions: privileges as intended (asserted)",
            _boundary_check(VERSIONS, _VERSION_INSERT, (), delete=False, tag="av1"),
        ),
        _s(
            "agent publications (append-only history)",
            f"CREATE TABLE {PUBLICATIONS} (\n"
            "  seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  agent_id uuid NOT NULL,\n"
            "  version integer NOT NULL,\n"
            "  published_by uuid NOT NULL,\n"
            "  published_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT agent_publications_version_fk FOREIGN KEY (agent_id, version, tenant_id) "
            f"REFERENCES {VERSIONS} (agent_id, version, tenant_id)\n"
            ")",
        ),
        _s(
            "agent publications: current-version index",
            f"CREATE INDEX agent_publications_current_idx ON {PUBLICATIONS} (tenant_id, agent_id, seq DESC)",
        ),
        *_protect(PUBLICATIONS),
        *_tenant_policies(PUBLICATIONS),
        *_grants(PUBLICATIONS, _PUBLICATION_INSERT, (), delete=False),
        _s(
            "agent publications: privileges as intended (asserted)",
            _boundary_check(PUBLICATIONS, _PUBLICATION_INSERT, (), delete=False, tag="av1"),
        ),
        _s(
            "tasks: the pinned agent version",
            f"ALTER TABLE {TASKS} ADD COLUMN agent_version integer "
            "CONSTRAINT tasks_agent_version_check CHECK (agent_version >= 1) "
            "CONSTRAINT tasks_agent_version_needs_agent CHECK (agent_version IS NULL OR agent_id IS NOT NULL), "
            "ADD CONSTRAINT tasks_agent_version_fk FOREIGN KEY (agent_id, agent_version, tenant_id) "
            f"REFERENCES {VERSIONS} (agent_id, version, tenant_id)",
        ),
        _s(
            "tasks: the pin is set at creation and re-set only by assignment",
            f"GRANT INSERT (agent_version), UPDATE (agent_version) ON TABLE {TASKS} TO {APP_ROLE}",
        ),
        _s(
            "tasks: privileges as intended (asserted)",
            _boundary_check(TASKS, _TASK_INSERT, _TASK_UPDATE, delete=False, tag="av1"),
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
            f"REVOKE EXECUTE ON FUNCTION {CURRENT_TENANT} FROM {OWNER_ROLE}",
        ),
        _s(
            "current_tenant_id: owner and application only (asserted)",
            acl_check(CURRENT_TENANT, (APP_ROLE,), SEC_OWNER_ROLE),
        ),
    )
    return out


def downgrade_statements() -> list[Statement]:
    """Refuses while any version exists (every pin refers to one, so this covers the pins too)."""
    return _as(
        OWNER_ROLE,
        *_no_data(PUBLICATIONS, VERSIONS),
        _s(
            "tasks: drop the pinned agent version",
            f"ALTER TABLE {TASKS} DROP COLUMN agent_version",
        ),
        _s("drop publications", f"DROP TABLE {PUBLICATIONS}"),
        _s("drop versions", f"DROP TABLE {VERSIONS}"),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
