# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``cn1_0001``: connections, their sealed credentials, OAuth states and tool executions.
Reviewed offline only; NOT applied.

Same isolation as the other tenant tables (DECISIONS S1, S3b): forced RLS, policies for
``nexoro_app`` only comparing ``tenant_id`` with ``nexoro_sec.current_tenant_id()``, exact
column-level grants, the boundary asserted inside the migration, composite ``(…_id, tenant_id)``
foreign keys.

Credentials (SEC-C5): the database only ever holds CIPHERTEXT. ``connection_credentials`` stores the
AES-GCM output (key id, nonce, ciphertext) of the application; the key is never in the database, and
the associated data binds each row to its tenant and connection, so a copied row does not open.
Credentials sit in their own table so listings of connections can never select them, and so the
application role gets a DELETE grant there only: revoking a connection removes its credential row.
The database cannot check that a ciphertext is well formed beyond its size; that is the cipher's job.

- ``connections`` are never deleted (status ``revoked`` keeps the history executions point at); only
  status, revocation time, credential version and update time can change.
- ``tool_executions`` are append-only: metadata, never payloads or credentials.
- ``oauth_states`` hold only a HASH of the state and the sealed PKCE verifier, are consumed with a
  single UPDATE, and are never deleted by the application role.
"""

from typing import Final

from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE, SCHEMA_APP, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.db.tenant_sql import CURRENT_TENANT, acl_check
from app.skills.sql import (
    _boundary_check,
    _grants,
    _no_data,
    _policy,
    _protect,
)
from app.tasks.sql import REVISION as PREVIOUS_REVISION

REVISION: Final = "cn1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

CONNECTIONS: Final = f"{SCHEMA_APP}.connections"
CREDENTIALS: Final = f"{SCHEMA_APP}.connection_credentials"
STATES: Final = f"{SCHEMA_APP}.oauth_states"
EXECUTIONS: Final = f"{SCHEMA_APP}.tool_executions"
_TENANTS: Final = f"{SCHEMA_APP}.tenants"
_AGENTS: Final = f"{SCHEMA_APP}.agents"
_VERSIONS: Final = f"{SCHEMA_APP}.skill_versions"
_TASKS: Final = f"{SCHEMA_APP}.tasks"

_CONNECTION_INSERT = (
    "id",
    "tenant_id",
    "connector_id",
    "label",
    "auth_type",
    "scopes",
    "created_by",
)
_CONNECTION_UPDATE = ("status", "revoked_at", "credential_version", "updated_at")
_CREDENTIAL_INSERT = ("connection_id", "tenant_id", "key_id", "nonce", "ciphertext")
_CREDENTIAL_UPDATE = ("key_id", "nonce", "ciphertext", "updated_at")
_STATE_INSERT = (
    "state_hash",
    "tenant_id",
    "user_id",
    "connector_id",
    "scopes",
    "label",
    "key_id",
    "nonce",
    "ciphertext",
    "expires_at",
)
_STATE_UPDATE = ("consumed_at",)
_EXECUTION_INSERT = (
    "id",
    "tenant_id",
    "tool_id",
    "tool_version",
    "connection_id",
    "agent_id",
    "skill_id",
    "skill_version",
    "task_id",
    "status",
    "error_code",
    "duration_ms",
    "input_digest",
    "output_bytes",
    "created_by",
)

# (table, policy-name prefix, commands) in creation order
POLICIES: Final = {
    CONNECTIONS: ("cn1_connections", ("SELECT", "INSERT", "UPDATE")),
    CREDENTIALS: ("cn1_credentials", ("SELECT", "INSERT", "UPDATE", "DELETE")),
    STATES: ("cn1_states", ("SELECT", "INSERT", "UPDATE")),
    EXECUTIONS: ("cn1_executions", ("SELECT", "INSERT")),
}


def policy_name(table: str, command: str) -> str:
    return f"{POLICIES[table][0]}_{command.lower()}"


_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{CURRENT_TENANT}') IS NULL
     OR pg_catalog.to_regclass('{SCHEMA_APP}.tasks') IS NULL THEN
    RAISE EXCEPTION 'cn1 prerequisite: apply tsk1_0001 first';
  END IF;
END
$do$"""

_ERROR_CODE = "'^[a-z][a-z0-9_.-]{0,63}$'"


def _tenant_policies(table: str) -> list[Statement]:
    return [_policy(table, policy_name(table, c), c) for c in POLICIES[table][1]]


def _sealed_columns() -> str:
    return (
        "  key_id text NOT NULL CHECK (key_id ~ '^[A-Za-z0-9._-]{1,64}$'),\n"
        "  nonce bytea NOT NULL CHECK (pg_catalog.octet_length(nonce) = 12),\n"
        "  ciphertext bytea NOT NULL CHECK (pg_catalog.octet_length(ciphertext) BETWEEN 17 AND 8192),\n"
    )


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
            "connections",
            f"CREATE TABLE {CONNECTIONS} (\n"
            "  id uuid PRIMARY KEY,\n"
            f"  tenant_id uuid NOT NULL REFERENCES {_TENANTS} (id),\n"
            "  connector_id text NOT NULL CONSTRAINT connections_connector_check "
            "CHECK (connector_id ~ '^[a-z][a-z0-9_-]{0,31}$'),\n"
            "  label text NOT NULL CONSTRAINT connections_label_check "
            "CHECK (pg_catalog.char_length(label) BETWEEN 1 AND 100),\n"
            "  auth_type text NOT NULL CONSTRAINT connections_auth_check CHECK (auth_type IN ('oauth2')),\n"
            "  status text NOT NULL DEFAULT 'active' CONSTRAINT connections_status_check "
            "CHECK (status IN ('active', 'revoked')),\n"
            "  scopes text[] NOT NULL CONSTRAINT connections_scopes_check "
            "CHECK (pg_catalog.cardinality(scopes) BETWEEN 1 AND 20),\n"
            "  created_by uuid NOT NULL,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  revoked_at timestamptz,\n"
            "  credential_version integer NOT NULL DEFAULT 1 CONSTRAINT connections_version_check "
            "CHECK (credential_version >= 1),\n"
            "  CONSTRAINT connections_revoked_rule CHECK ((status = 'revoked') = (revoked_at IS NOT NULL)),\n"
            "  CONSTRAINT connections_id_tenant_key UNIQUE (id, tenant_id)\n"
            ")",
        ),
        _s(
            "connections: tenant index",
            f"CREATE INDEX connections_tenant_idx ON {CONNECTIONS} (tenant_id, connector_id, created_at)",
        ),
        *_protect(CONNECTIONS),
        *_tenant_policies(CONNECTIONS),
        *_grants(CONNECTIONS, _CONNECTION_INSERT, _CONNECTION_UPDATE, delete=False),
        _s(
            "connections: privileges as intended (asserted)",
            _boundary_check(
                CONNECTIONS, _CONNECTION_INSERT, _CONNECTION_UPDATE, delete=False, tag="cn1"
            ),
        ),
        _s(
            "connection credentials (sealed)",
            f"CREATE TABLE {CREDENTIALS} (\n"
            "  connection_id uuid PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            f"{_sealed_columns()}"
            "  updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT credentials_connection_fk FOREIGN KEY (connection_id, tenant_id) "
            f"REFERENCES {CONNECTIONS} (id, tenant_id)\n"
            ")",
        ),
        *_protect(CREDENTIALS),
        *_tenant_policies(CREDENTIALS),
        *_grants(CREDENTIALS, _CREDENTIAL_INSERT, _CREDENTIAL_UPDATE, delete=True),
        _s(
            "credentials: privileges as intended (asserted)",
            _boundary_check(
                CREDENTIALS, _CREDENTIAL_INSERT, _CREDENTIAL_UPDATE, delete=True, tag="cn1"
            ),
        ),
        _s(
            "oauth states",
            f"CREATE TABLE {STATES} (\n"
            "  state_hash text PRIMARY KEY CONSTRAINT states_hash_check CHECK (state_hash ~ '^[0-9a-f]{64}$'),\n"
            f"  tenant_id uuid NOT NULL REFERENCES {_TENANTS} (id),\n"
            "  user_id uuid NOT NULL,\n"
            "  connector_id text NOT NULL CONSTRAINT states_connector_check "
            "CHECK (connector_id ~ '^[a-z][a-z0-9_-]{0,31}$'),\n"
            "  scopes text[] NOT NULL CONSTRAINT states_scopes_check "
            "CHECK (pg_catalog.cardinality(scopes) BETWEEN 1 AND 20),\n"
            "  label text NOT NULL CONSTRAINT states_label_check "
            "CHECK (pg_catalog.char_length(label) BETWEEN 1 AND 100),\n"
            f"{_sealed_columns()}"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  expires_at timestamptz NOT NULL,\n"
            "  consumed_at timestamptz\n"
            ")",
        ),
        _s(
            "oauth states: expiry index", f"CREATE INDEX states_expiry_idx ON {STATES} (expires_at)"
        ),
        *_protect(STATES),
        *_tenant_policies(STATES),
        *_grants(STATES, _STATE_INSERT, _STATE_UPDATE, delete=False),
        _s(
            "oauth states: privileges as intended (asserted)",
            _boundary_check(STATES, _STATE_INSERT, _STATE_UPDATE, delete=False, tag="cn1"),
        ),
        _s(
            "tool executions",
            f"CREATE TABLE {EXECUTIONS} (\n"
            "  id uuid PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  tool_id text NOT NULL CONSTRAINT executions_tool_check "
            "CHECK (tool_id ~ '^[a-z][a-z0-9_.-]{0,63}$'),\n"
            "  tool_version integer NOT NULL CONSTRAINT executions_tool_version_check CHECK (tool_version >= 1),\n"
            "  connection_id uuid NOT NULL,\n"
            "  agent_id uuid NOT NULL,\n"
            "  skill_id uuid,\n"
            "  skill_version integer,\n"
            "  task_id uuid,\n"
            "  status text NOT NULL CONSTRAINT executions_status_check "
            "CHECK (status IN ('succeeded', 'failed', 'denied')),\n"
            f"  error_code text CONSTRAINT executions_error_check CHECK (error_code IS NULL OR error_code ~ {_ERROR_CODE}),\n"
            "  duration_ms integer NOT NULL CONSTRAINT executions_duration_check CHECK (duration_ms >= 0),\n"
            "  input_digest text NOT NULL CONSTRAINT executions_digest_check CHECK (input_digest ~ '^[0-9a-f]{64}$'),\n"
            "  output_bytes integer CONSTRAINT executions_output_check CHECK (output_bytes IS NULL OR output_bytes >= 0),\n"
            "  created_by uuid NOT NULL,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT executions_skill_pin_rule CHECK ((skill_id IS NULL) = (skill_version IS NULL)),\n"
            "  CONSTRAINT executions_outcome_rule CHECK ((status = 'succeeded') = (error_code IS NULL)),\n"
            "  CONSTRAINT executions_connection_fk FOREIGN KEY (connection_id, tenant_id) "
            f"REFERENCES {CONNECTIONS} (id, tenant_id),\n"
            "  CONSTRAINT executions_agent_fk FOREIGN KEY (agent_id, tenant_id) "
            f"REFERENCES {_AGENTS} (id, tenant_id),\n"
            "  CONSTRAINT executions_skill_fk FOREIGN KEY (skill_id, skill_version, tenant_id) "
            f"REFERENCES {_VERSIONS} (skill_id, version, tenant_id),\n"
            "  CONSTRAINT executions_task_fk FOREIGN KEY (task_id, tenant_id) "
            f"REFERENCES {_TASKS} (id, tenant_id)\n"
            ")",
        ),
        _s(
            "tool executions: history indexes",
            f"CREATE INDEX executions_tenant_idx ON {EXECUTIONS} (tenant_id, created_at DESC)",
        ),
        _s(
            "tool executions: task index",
            f"CREATE INDEX executions_task_idx ON {EXECUTIONS} (tenant_id, task_id) WHERE task_id IS NOT NULL",
        ),
        *_protect(EXECUTIONS),
        *_tenant_policies(EXECUTIONS),
        *_grants(EXECUTIONS, _EXECUTION_INSERT, (), delete=False),
        _s(
            "tool executions: privileges as intended (asserted)",
            _boundary_check(EXECUTIONS, _EXECUTION_INSERT, (), delete=False, tag="cn1"),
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
    """Dependents first. Refuses while any of the four tables holds data."""
    return _as(
        OWNER_ROLE,
        *_no_data(EXECUTIONS, STATES, CREDENTIALS, CONNECTIONS),
        _s("drop executions", f"DROP TABLE {EXECUTIONS}"),
        _s("drop oauth states", f"DROP TABLE {STATES}"),
        _s("drop credentials", f"DROP TABLE {CREDENTIALS}"),
        _s("drop connections", f"DROP TABLE {CONNECTIONS}"),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
