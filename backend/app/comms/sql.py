# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``ai1_0001``: agent identity attributes and communication channels.

- ``agents`` gains ``role`` (free text), ``lifecycle`` (``active`` | ``retired``; retirement is final,
  enforced by the service) and ``parent_agent_id`` (the hierarchy; a composite foreign key keeps the
  parent in the SAME tenant). Existing agents become active, top-level and role-less. The id and
  tenant stay immutable because ``nexoro_app`` can never update those columns.
- ``connections.auth_type`` also accepts ``api_key`` (a key the tenant owns at the provider, sealed
  exactly like an OAuth token in the existing credentials table).
- ``channels``: a communication identity of the TENANT at a provider connection (email today).
  ``nexoro_app`` inserts, and may change ONLY ``status``; it never deletes.
- ``channel_agents``: the explicit grant of one channel to one agent, with a separate send flag.
  Composite foreign keys to the channel and to the agent make a cross-tenant grant impossible in the
  database itself. ``nexoro_app`` inserts, changes only ``can_send`` and deletes (unassigns).
- ``channel_events``: one row per provider event id per channel (the duplicate-delivery key is a
  UNIQUE constraint, so concurrent redeliveries store one row). Append-only.

Row-level security is enabled and forced on every new table with the standard tenant policy. The
downgrade refuses while any channel, assignment, event, API-key connection, non-default identity
attribute or retired agent exists."""

from typing import Final

from app.agents.coordinator_sql import INSERT_COLUMNS as AGENT_INSERT
from app.agents.coordinator_sql import REVISION as PREVIOUS_REVISION
from app.agents.coordinator_sql import UPDATE_COLUMNS as AGENT_UPDATE
from app.agents.sql import TABLE as AGENTS
from app.connectors.sql import CONNECTIONS
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE, SCHEMA_APP, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.db.tenant_sql import CURRENT_TENANT, acl_check
from app.skills.sql import _boundary_check, _grants, _policy, _protect

REVISION: Final = "ai1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

CHANNELS: Final = f"{SCHEMA_APP}.channels"
ASSIGNMENTS: Final = f"{SCHEMA_APP}.channel_agents"
EVENTS: Final = f"{SCHEMA_APP}.channel_events"

IDENTITY_COLUMNS: Final = ("role", "lifecycle", "parent_agent_id")
AGENT_INSERT_ALL: Final = (*AGENT_INSERT, "role", "parent_agent_id")
AGENT_UPDATE_ALL: Final = (*AGENT_UPDATE, *IDENTITY_COLUMNS)
CHANNEL_INSERT: Final = (
    "id", "tenant_id", "connection_id", "kind", "provider", "external_id", "address", "shared",
    "created_by",
)  # fmt: skip
CHANNEL_UPDATE: Final = ("status",)
ASSIGNMENT_INSERT: Final = ("channel_id", "agent_id", "tenant_id", "can_send", "granted_by")
ASSIGNMENT_UPDATE: Final = ("can_send",)
EVENT_INSERT: Final = (
    "id", "tenant_id", "channel_id", "event_id", "message_id", "thread_id", "sender", "subject",
    "text", "received_at",
)  # fmt: skip

POLICIES: Final = {
    CHANNELS: ("ai1_channels", ("SELECT", "INSERT", "UPDATE")),
    ASSIGNMENTS: ("ai1_assignments", ("SELECT", "INSERT", "UPDATE", "DELETE")),
    EVENTS: ("ai1_events", ("SELECT", "INSERT")),
}

_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{CURRENT_TENANT}') IS NULL
     OR pg_catalog.to_regclass('{CONNECTIONS}') IS NULL
     OR pg_catalog.to_regclass('{AGENTS}') IS NULL
     OR NOT EXISTS (SELECT 1 FROM pg_catalog.pg_attribute
                    WHERE attrelid = '{AGENTS}'::pg_catalog.regclass AND attname = 'coordinator'
                      AND NOT attisdropped) THEN
    RAISE EXCEPTION 'ai1 prerequisite: apply co1_0001 first';
  END IF;
END
$do$"""

_DOWNGRADE_GUARD = f"""DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM {CHANNELS})
     OR EXISTS (SELECT 1 FROM {ASSIGNMENTS})
     OR EXISTS (SELECT 1 FROM {EVENTS})
     OR EXISTS (SELECT 1 FROM {CONNECTIONS} WHERE auth_type = 'api_key')
     OR EXISTS (SELECT 1 FROM {AGENTS} WHERE role <> '' OR lifecycle <> 'active' OR parent_agent_id IS NOT NULL) THEN
    RAISE EXCEPTION 'ai1 downgrade refused: channels, mail data, API-key connections or agent identity data exist';
  END IF;
END
$do$"""


def policy_name(table: str, command: str) -> str:
    return f"{POLICIES[table][0]}_{command.lower()}"


def _policies(table: str) -> list[Statement]:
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
            "agents: identity attributes (existing agents are active, top level, role-less)",
            f"ALTER TABLE {AGENTS} ADD COLUMN role text NOT NULL DEFAULT '' CONSTRAINT agents_role_check CHECK (pg_catalog.char_length(role) <= 100), "
            "ADD COLUMN lifecycle text NOT NULL DEFAULT 'active' CONSTRAINT agents_lifecycle_check CHECK (lifecycle IN ('active', 'retired')), "
            "ADD COLUMN parent_agent_id uuid, "
            "ADD CONSTRAINT agents_parent_not_self CHECK (parent_agent_id IS NULL OR parent_agent_id <> id), "
            f"ADD CONSTRAINT agents_parent_fk FOREIGN KEY (parent_agent_id, tenant_id) REFERENCES {AGENTS} (id, tenant_id)",
        ),
        _s(
            "agents: identity attributes can be set at creation",
            f"GRANT INSERT (role, parent_agent_id) ON TABLE {AGENTS} TO {APP_ROLE}",
        ),
        _s(
            "agents: identity attributes can be changed (never the id or the tenant)",
            f"GRANT UPDATE (role, lifecycle, parent_agent_id) ON TABLE {AGENTS} TO {APP_ROLE}",
        ),
        _s(
            "agents: privileges as intended (asserted)",
            _boundary_check(AGENTS, AGENT_INSERT_ALL, AGENT_UPDATE_ALL, delete=False, tag="ai1"),
        ),
        _s(
            "connections: an API key is a connection kind too",
            f"ALTER TABLE {CONNECTIONS} DROP CONSTRAINT connections_auth_check",
        ),
        _s(
            "connections: oauth2 or api_key",
            f"ALTER TABLE {CONNECTIONS} ADD CONSTRAINT connections_auth_check CHECK (auth_type IN ('oauth2', 'api_key'))",
        ),
        _s(
            "channels (a communication identity of the tenant)",
            f"CREATE TABLE {CHANNELS} (\n"
            "  id uuid PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  connection_id uuid NOT NULL,\n"
            "  kind text NOT NULL CONSTRAINT channels_kind_check CHECK (kind IN ('email')),\n"
            "  provider text NOT NULL CONSTRAINT channels_provider_check CHECK (provider ~ '^[a-z][a-z0-9_-]{0,31}$'),\n"
            "  external_id text NOT NULL CONSTRAINT channels_external_check CHECK (pg_catalog.char_length(external_id) BETWEEN 1 AND 320),\n"
            "  address text NOT NULL CONSTRAINT channels_address_check CHECK (pg_catalog.char_length(address) BETWEEN 3 AND 320),\n"
            "  shared boolean NOT NULL,\n"
            "  status text NOT NULL DEFAULT 'active' CONSTRAINT channels_status_check CHECK (status IN ('active', 'deactivated')),\n"
            "  created_by uuid NOT NULL,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT channels_id_tenant_key UNIQUE (id, tenant_id),\n"
            "  CONSTRAINT channels_inbox_key UNIQUE (tenant_id, provider, external_id),\n"
            f"  CONSTRAINT channels_connection_fk FOREIGN KEY (connection_id, tenant_id) REFERENCES {CONNECTIONS} (id, tenant_id)\n"
            ")",
        ),
        *_protect(CHANNELS),
        *_policies(CHANNELS),
        *_grants(CHANNELS, CHANNEL_INSERT, CHANNEL_UPDATE, delete=False),
        _s(
            "channels: privileges as intended (asserted)",
            _boundary_check(CHANNELS, CHANNEL_INSERT, CHANNEL_UPDATE, delete=False, tag="ai1"),
        ),
        _s(
            "channel assignments (one channel granted to one agent)",
            f"CREATE TABLE {ASSIGNMENTS} (\n"
            "  channel_id uuid NOT NULL,\n"
            "  agent_id uuid NOT NULL,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  can_send boolean NOT NULL DEFAULT false,\n"
            "  granted_by uuid NOT NULL,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  PRIMARY KEY (channel_id, agent_id),\n"
            f"  CONSTRAINT channel_agents_channel_fk FOREIGN KEY (channel_id, tenant_id) REFERENCES {CHANNELS} (id, tenant_id),\n"
            f"  CONSTRAINT channel_agents_agent_fk FOREIGN KEY (agent_id, tenant_id) REFERENCES {AGENTS} (id, tenant_id)\n"
            ")",
        ),
        _s(
            "channel assignments: the agent's channels",
            f"CREATE INDEX channel_agents_agent_idx ON {ASSIGNMENTS} (tenant_id, agent_id)",
        ),
        *_protect(ASSIGNMENTS),
        *_policies(ASSIGNMENTS),
        *_grants(ASSIGNMENTS, ASSIGNMENT_INSERT, ASSIGNMENT_UPDATE, delete=True),
        _s(
            "channel assignments: privileges as intended (asserted)",
            _boundary_check(
                ASSIGNMENTS, ASSIGNMENT_INSERT, ASSIGNMENT_UPDATE, delete=True, tag="ai1"
            ),
        ),
        _s(
            "channel events (one row per provider event, append only)",
            f"CREATE TABLE {EVENTS} (\n"
            "  id uuid PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  channel_id uuid NOT NULL,\n"
            "  event_id text NOT NULL CONSTRAINT channel_events_event_check CHECK (pg_catalog.char_length(event_id) BETWEEN 1 AND 200),\n"
            "  message_id text NOT NULL CONSTRAINT channel_events_message_check CHECK (pg_catalog.char_length(message_id) BETWEEN 1 AND 300),\n"
            "  thread_id text NOT NULL DEFAULT '' CONSTRAINT channel_events_thread_check CHECK (pg_catalog.char_length(thread_id) <= 300),\n"
            "  sender text NOT NULL DEFAULT '' CONSTRAINT channel_events_sender_check CHECK (pg_catalog.char_length(sender) <= 500),\n"
            "  subject text NOT NULL DEFAULT '' CONSTRAINT channel_events_subject_check CHECK (pg_catalog.char_length(subject) <= 500),\n"
            "  text text NOT NULL DEFAULT '' CONSTRAINT channel_events_text_check CHECK (pg_catalog.char_length(text) <= 20000),\n"
            "  received_at timestamptz NOT NULL,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT channel_events_once UNIQUE (tenant_id, channel_id, event_id),\n"
            f"  CONSTRAINT channel_events_channel_fk FOREIGN KEY (channel_id, tenant_id) REFERENCES {CHANNELS} (id, tenant_id)\n"
            ")",
        ),
        _s(
            "channel events: newest first per channel",
            f"CREATE INDEX channel_events_channel_idx ON {EVENTS} (tenant_id, channel_id, received_at DESC)",
        ),
        *_protect(EVENTS),
        *_policies(EVENTS),
        *_grants(EVENTS, EVENT_INSERT, (), delete=False),
        _s(
            "channel events: privileges as intended (asserted)",
            _boundary_check(EVENTS, EVENT_INSERT, (), delete=False, tag="ai1"),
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
    """Refuses while any channel, assignment, event, API-key connection or identity data exists."""
    return _as(
        OWNER_ROLE,
        # forced RLS would hide every row from the owner, so the check lifts FORCE for the check only
        _s(
            "look at channels without forced RLS",
            f"ALTER TABLE {CHANNELS} NO FORCE ROW LEVEL SECURITY",
        ),
        _s(
            "look at assignments without forced RLS",
            f"ALTER TABLE {ASSIGNMENTS} NO FORCE ROW LEVEL SECURITY",
        ),
        _s(
            "look at events without forced RLS", f"ALTER TABLE {EVENTS} NO FORCE ROW LEVEL SECURITY"
        ),
        _s(
            "look at connections without forced RLS",
            f"ALTER TABLE {CONNECTIONS} NO FORCE ROW LEVEL SECURITY",
        ),
        _s(
            "look at agents without forced RLS", f"ALTER TABLE {AGENTS} NO FORCE ROW LEVEL SECURITY"
        ),
        _s("refuse while channels, mail data or identity data exist", _DOWNGRADE_GUARD),
        _s("connections: forced RLS again", f"ALTER TABLE {CONNECTIONS} FORCE ROW LEVEL SECURITY"),
        _s("agents: forced RLS again", f"ALTER TABLE {AGENTS} FORCE ROW LEVEL SECURITY"),
        _s("drop channel events", f"DROP TABLE {EVENTS}"),
        _s("drop channel assignments", f"DROP TABLE {ASSIGNMENTS}"),
        _s("drop channels", f"DROP TABLE {CHANNELS}"),
        _s(
            "connections: drop the widened rule",
            f"ALTER TABLE {CONNECTIONS} DROP CONSTRAINT connections_auth_check",
        ),
        _s(
            "connections: oauth2 only again",
            f"ALTER TABLE {CONNECTIONS} ADD CONSTRAINT connections_auth_check CHECK (auth_type IN ('oauth2'))",
        ),
        _s(
            "agents: drop the identity attributes",
            f"ALTER TABLE {AGENTS} DROP CONSTRAINT agents_parent_fk, DROP CONSTRAINT agents_parent_not_self, "
            "DROP COLUMN parent_agent_id, DROP COLUMN lifecycle, DROP COLUMN role",
        ),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
