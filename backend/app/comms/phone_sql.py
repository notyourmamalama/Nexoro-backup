# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``ph1_0001``: inbound phone (S4-T19a).

- ``channels.kind`` also accepts ``voice`` (the channel IS the number). A DEACTIVATED voice channel no
  longer holds its number, so a number moved to another agent can be linked again; other kinds are unchanged.
- ``phone_numbers``: one provider number per agent (a partial unique index), with the state of its setup.
- ``call_sessions``: one row per provider call per channel; events merge into it in any order.
- ``connection_events`` also accepts the owner's phone operations (the audit trail stays append only).

Both tables have forced row-level security; ``nexoro_app`` inserts, updates the listed columns and never
deletes. The downgrade refuses while any phone data exists. Reviewed offline only."""

from typing import Final

from app.agents.sql import TABLE as AGENTS
from app.comms.kinds_sql import REVISION as PREVIOUS_REVISION
from app.comms.sql import CHANNELS
from app.connectors.lifecycle_sql import EVENTS as CONNECTION_EVENTS
from app.connectors.lifecycle_sql import KINDS as LIFECYCLE_KINDS
from app.connectors.sql import CONNECTIONS
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import OWNER_ROLE, SCHEMA_APP, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.db.tenant_sql import CURRENT_TENANT
from app.skills.sql import _boundary_check, _grants, _policy, _protect

REVISION: Final = "ph1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

NUMBERS: Final = f"{SCHEMA_APP}.phone_numbers"
CALLS: Final = f"{SCHEMA_APP}.call_sessions"
PHONE_EVENT_KINDS: Final = (
    "number_provisioned", "incoming_action_set", "number_moved", "release_requested", "number_released",
)  # fmt: skip

NUMBER_INSERT: Final = (
    "id",
    "tenant_id",
    "agent_id",
    "org_connection_id",
    "identity_id",
    "created_by",
)
NUMBER_UPDATE: Final = (
    "agent_id",
    "identity_id",
    "provider_number_id",
    "number",
    "state",
    "verified_at",
    "updated_at",
)
CALL_INSERT: Final = (
    "id", "tenant_id", "channel_id", "call_id", "caller", "status", "hangup_reason", "duration_seconds",
    "has_voicemail", "has_recording",
)  # fmt: skip
CALL_UPDATE: Final = (
    "caller", "status", "hangup_reason", "duration_seconds", "has_voicemail", "has_recording", "task_id",
    "updated_at",
)  # fmt: skip
POLICIES: Final = {NUMBERS: "ph1_numbers", CALLS: "ph1_calls"}
_COMMANDS: Final = ("SELECT", "INSERT", "UPDATE")

_DOWNGRADE_GUARD = f"""DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM {NUMBERS}) OR EXISTS (SELECT 1 FROM {CALLS})
     OR EXISTS (SELECT 1 FROM {CHANNELS} WHERE kind = 'voice')
     OR EXISTS (SELECT 1 FROM {CONNECTION_EVENTS} WHERE event_type IN ({", ".join(f"'{k}'" for k in PHONE_EVENT_KINDS)})) THEN
    RAISE EXCEPTION 'ph1 downgrade refused: phone data exists';
  END IF;
END
$do$"""


def _checks(channel_kinds: str, event_kinds: tuple[str, ...]) -> list[Statement]:
    listed = ", ".join(f"'{k}'" for k in event_kinds)
    return [
        _s(
            f"channels: kinds {channel_kinds}",
            f"ALTER TABLE {CHANNELS} DROP CONSTRAINT channels_kind_check, "
            f"ADD CONSTRAINT channels_kind_check CHECK (kind IN ({channel_kinds}))",
        ),
        _s(
            f"connection events: {len(event_kinds)} types",
            f"ALTER TABLE {CONNECTION_EVENTS} DROP CONSTRAINT connection_events_type_check, "
            f"ADD CONSTRAINT connection_events_type_check CHECK (event_type IN ({listed}))",
        ),
    ]


def _table(
    table: str, label: str, ddl: str, inserts: tuple[str, ...], updates: tuple[str, ...]
) -> list[Statement]:
    return [
        _s(label, ddl),
        *_protect(table),
        *[_policy(table, f"{POLICIES[table]}_{c.lower()}", c) for c in _COMMANDS],
        *_grants(table, inserts, updates, delete=False),
        _s(f"{label}: privileges as intended (asserted)", _boundary_check(table, inserts, updates, delete=False, tag="ph1")),
    ]  # fmt: skip


def upgrade_statements() -> list[Statement]:
    out = _as(
        SEC_OWNER_ROLE,
        _s("temporary: owner may reference the tenant (schema)", f"GRANT USAGE ON SCHEMA {SCHEMA_SEC} TO {OWNER_ROLE}"),
        _s("temporary: owner may reference the tenant (function)", f"GRANT EXECUTE ON FUNCTION {CURRENT_TENANT} TO {OWNER_ROLE}"),
    )  # fmt: skip
    out += _as(
        OWNER_ROLE,
        *_checks("'email', 'chat', 'phone', 'voice'", (*LIFECYCLE_KINDS, *PHONE_EVENT_KINDS)),
        _s(
            "channels: drop the identity constraint",
            f"ALTER TABLE {CHANNELS} DROP CONSTRAINT channels_inbox_key",
        ),
        _s(
            "channels: one per identity, except retired voice channels",
            f"CREATE UNIQUE INDEX channels_inbox_key ON {CHANNELS} (tenant_id, provider, external_id) WHERE kind <> 'voice' OR status = 'active'",
        ),
        *_table(
            NUMBERS,
            "phone numbers",
            f"CREATE TABLE {NUMBERS} (\n"
            "  id uuid PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  agent_id uuid NOT NULL,\n"
            "  org_connection_id uuid NOT NULL,\n"
            "  identity_id text NOT NULL CONSTRAINT phone_numbers_identity_check CHECK (pg_catalog.char_length(identity_id) BETWEEN 1 AND 200),\n"
            "  provider_number_id text CONSTRAINT phone_numbers_ref_check CHECK (pg_catalog.char_length(provider_number_id) BETWEEN 1 AND 200),\n"
            "  number text CONSTRAINT phone_numbers_number_check CHECK (pg_catalog.char_length(number) BETWEEN 8 AND 16),\n"
            "  state text NOT NULL DEFAULT 'provisioning' CONSTRAINT phone_numbers_state_check CHECK (state IN ('provisioning', 'active', 'unsafe', 'uncertain', 'failed', 'released')),\n"
            "  verified_at timestamptz,\n"
            "  created_by uuid NOT NULL,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            f"  CONSTRAINT phone_numbers_agent_fk FOREIGN KEY (agent_id, tenant_id) REFERENCES {AGENTS} (id, tenant_id),\n"
            f"  CONSTRAINT phone_numbers_connection_fk FOREIGN KEY (org_connection_id, tenant_id) REFERENCES {CONNECTIONS} (id, tenant_id)\n"
            ")",
            NUMBER_INSERT,
            NUMBER_UPDATE,
        ),
        _s(
            "phone numbers: one per agent",
            f"CREATE UNIQUE INDEX phone_numbers_one_per_agent ON {NUMBERS} (tenant_id, agent_id) WHERE state NOT IN ('failed', 'released')",
        ),
        *_table(
            CALLS,
            "call sessions",
            f"CREATE TABLE {CALLS} (\n"
            "  id uuid PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  channel_id uuid NOT NULL,\n"
            "  call_id text NOT NULL CONSTRAINT call_sessions_call_check CHECK (pg_catalog.char_length(call_id) BETWEEN 1 AND 300),\n"
            "  caller text NOT NULL DEFAULT '' CONSTRAINT call_sessions_caller_check CHECK (pg_catalog.char_length(caller) <= 16),\n"
            "  status text NOT NULL CONSTRAINT call_sessions_status_check CHECK (status IN ('unknown', 'in_progress', 'ended', 'failed', 'missed', 'voicemail')),\n"
            "  hangup_reason text NOT NULL DEFAULT '' CONSTRAINT call_sessions_hangup_check CHECK (pg_catalog.char_length(hangup_reason) <= 32),\n"
            "  duration_seconds integer CONSTRAINT call_sessions_duration_check CHECK (duration_seconds >= 0),\n"
            "  has_voicemail boolean NOT NULL DEFAULT false,\n"
            "  has_recording boolean NOT NULL DEFAULT false,\n"
            "  task_id uuid,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT call_sessions_once UNIQUE (tenant_id, channel_id, call_id),\n"
            f"  CONSTRAINT call_sessions_channel_fk FOREIGN KEY (channel_id, tenant_id) REFERENCES {CHANNELS} (id, tenant_id)\n"
            ")",
            CALL_INSERT,
            CALL_UPDATE,
        ),
    )
    out += _as(
        SEC_OWNER_ROLE,
        _s("revoke the temporary schema grant", f"REVOKE USAGE ON SCHEMA {SCHEMA_SEC} FROM {OWNER_ROLE}"),
        _s("revoke the temporary function grant", f"REVOKE EXECUTE ON FUNCTION {CURRENT_TENANT} FROM {OWNER_ROLE}"),
    )  # fmt: skip
    return out


def downgrade_statements() -> list[Statement]:
    """Refuses while any number, call, voice channel or phone audit event exists."""
    watched = (NUMBERS, CALLS, CHANNELS, CONNECTION_EVENTS)
    return _as(
        OWNER_ROLE,
        # forced RLS would hide every row from the owner, so the check lifts FORCE for the check only
        *[_s(f"look at {t} without forced RLS", f"ALTER TABLE {t} NO FORCE ROW LEVEL SECURITY") for t in watched],
        _s("refuse while phone data exists", _DOWNGRADE_GUARD),
        _s("channels: forced RLS again", f"ALTER TABLE {CHANNELS} FORCE ROW LEVEL SECURITY"),
        _s("connection events: forced RLS again", f"ALTER TABLE {CONNECTION_EVENTS} FORCE ROW LEVEL SECURITY"),
        _s("drop call sessions", f"DROP TABLE {CALLS}"),
        _s("drop phone numbers", f"DROP TABLE {NUMBERS}"),
        *_checks("'email', 'chat', 'phone'", LIFECYCLE_KINDS),
        _s("drop the identity index", f"DROP INDEX {SCHEMA_APP}.channels_inbox_key"),
        _s("channels: restore the identity constraint", f"ALTER TABLE {CHANNELS} ADD CONSTRAINT channels_inbox_key UNIQUE (tenant_id, provider, external_id)"),
    )  # fmt: skip


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
